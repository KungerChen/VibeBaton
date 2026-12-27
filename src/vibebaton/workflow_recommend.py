"""Deterministic Guided recommendations and provider readiness checks.

``recommend_workflow`` only reads its arguments. At launch, build a fresh
snapshot with ``build_readiness_snapshot`` and call ``validate_launch_selection``
before creating a run or starting a daemon. Decision handlers use
``rescan_auth_decision`` to check the provider named in an authentication decision.

The existing lineup contract contains no previous project size.  New lineups
therefore carry an optional ``size`` tag.  When submitting a retained lineup on
the next iteration, callers should set that tag to the preceding recommendation's
``size``.  Untagged legacy lineups have ``size_changed`` None: there is no basis
for claiming either a change or no change.

Small projects get a fixed lean team. Medium and large projects reuse a
ready automatic team from the same budget or use the current tiered default.
A ready team flagged ``customized`` is kept across sizes and budgets.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NotRequired, TypedDict, cast
from urllib.parse import urlsplit

from . import cli_registry, credentials, model_catalog, review_separation
from .config import BatonConfig, ProviderConfig
from .panel import resolve_panel
from .panel_isolation import read_only_cli_flags
from .rfc_checker import extract_verification_commands

if TYPE_CHECKING:
    from .db import StateStore

ProjectSize = Literal["small", "medium", "large"]
WorkflowMode = Literal["interactive", "overnight", "panel"]
ProviderKind = Literal["cli", "http"]
PlanFlow = Literal["lean", "full"]
BudgetProfile = Literal["eco", "balanced", "max_quality"]

_BUDGET_TIER_SHIFT: dict[BudgetProfile, dict[model_catalog.RoleTier, model_catalog.RoleTier]] = {
    "eco": {"L0": "L1", "L1": "L2", "L2": "L3"},
    "balanced": {},
    "max_quality": {"L3": "L2", "L2": "L1", "L1": "L0"},
}


def _normalize_budget(budget: str) -> BudgetProfile:
    return cast(BudgetProfile, budget) if budget in _BUDGET_TIER_SHIFT else "balanced"


class WorkflowLineup(TypedDict):
    """Role assignments, model choices, and optional recommendation size and budget."""

    roles: dict[str, str]
    model_overrides: dict[str, str]
    size: NotRequired[ProjectSize]
    customized: NotRequired[bool]  # True once the user changed the team by hand
    remembered: NotRequired[bool]  # made for an earlier run or while a tool was out, so later changes still count
    budget: NotRequired[BudgetProfile]


@dataclass(frozen=True)
class ProviderReadiness:
    """Non-secret provider facts. Both flags must be true to use a provider.

    For a CLI, credential readiness follows the registry's authentication
    check; local-profile drivers need no separate API key.  HTTP readiness is
    configuration and key presence, not a remote connectivity or quota test.
    """

    provider_id: str
    kind: ProviderKind
    provider_ready: bool
    credential_ready: bool


@dataclass(frozen=True)
class ReadinessSnapshot:
    """Immutable-by-convention facts gathered before the pure recommendation.

    ``panelist_providers`` contains the actual primary member targets. Member
    fallbacks are not sufficient: the engine does not try them for every kind
    of primary failure. The synthesizer is checked separately because role
    overrides do not change it.
    ``required_roles=None`` means unknown, not empty. ``default_lineup`` follows
    the catalog tiers adjusted for the budget (or the host-derived relay as a
    fallback). ``eco_lineup`` is the fixed lean small-project team.
    ``implicit_model_targets`` lists role/provider pairs for which the existing
    config can resolve a model without an explicit override; None means that
    information is unavailable. ``implicit_model_specs`` carries the resolved
    model spec for those pairs when known.
    """

    providers: tuple[ProviderReadiness, ...]
    default_lineup: WorkflowLineup | None = None
    panelist_providers: tuple[str, ...] = ()
    synthesizer_provider: str | None = None
    eco_lineup: WorkflowLineup | None = None
    preferred_lineup: WorkflowLineup | None = None
    required_roles: tuple[str, ...] | None = None
    implicit_model_targets: tuple[tuple[str, str], ...] | None = None
    # The resolved model catalog (per-provider allowed efforts); None means efforts are not checked.
    catalog: tuple[model_catalog.ModelCatalogEntry, ...] | None = None
    # The specialists a panel run consults, in order: {id, perspective, provider, model}.
    panel_members: tuple[dict[str, str], ...] = ()
    # Why no panel can be formed (``panel_needs_two_models``); None when one can.
    panel_error: str | None = None
    # The panel as a launch records it (``panel.panel_plan``); None when there is none.
    panel_plan: dict[str, Any] | None = None
    budget_profile: BudgetProfile = "balanced"
    # Resolved specs for implicit targets: (role, provider, "provider:model[@effort]").
    implicit_model_specs: tuple[tuple[str, str, str], ...] = ()
    # Roles whose project setting the user changed (``chosen_role_specs``).
    chosen_roles: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderHint:
    """Non-secret remediation details kept alongside the readiness snapshot."""

    auth_verified: bool = False
    installed: bool = False
    login_cmd: str | None = None
    api_key_env: str | None = None


ReadinessReason = Literal["not_installed", "not_authenticated", "missing_key", "unknown"]


class ProviderReadinessIssue(TypedDict):
    provider: str
    reason: ReadinessReason
    login_cmd: str | None
    api_key_env: str | None


class RoleReadinessIssue(ProviderReadinessIssue):
    role: str


class RoleFallbackWarning(RoleReadinessIssue):
    code: Literal["role_fallback_only"]
    fallback: str


@dataclass(frozen=True)
class RoleReadiness:
    not_ready: list[RoleReadinessIssue] = field(default_factory=list)
    warnings: list[RoleFallbackWarning] = field(default_factory=list)


@dataclass(frozen=True)
class WorkflowRecommendation:
    """The original M2-T1 recommendation fields, retained for compatibility."""

    mode: WorkflowMode
    preset: str | None
    lineup: WorkflowLineup | None
    size: ProjectSize | None
    reason_code: str
    explanation_key: str
    fallback: bool

    @property
    def size_changed(self) -> bool | None:
        """Unknown for recommendations made with the original constructor."""
        return None


@dataclass(frozen=True)
class ProviderSubstitution:
    role: str
    preferred_provider: str
    chosen_provider: str


@dataclass(frozen=True)
class DetailedWorkflowRecommendation(WorkflowRecommendation):
    """Returned recommendation; ``asdict`` includes the additional details."""

    size_changed: bool | None = None
    explanation_codes: tuple[str, ...] = ()
    substitutions: tuple[ProviderSubstitution, ...] = ()
    missing_panelists: tuple[str, ...] = ()
    # Saved team settings that were not legal and were changed: {role, before, after, reason}.
    effort_changes: tuple[dict[str, str], ...] = ()
    # The specialists a panel run consults: {id, perspective, provider, model}.
    panelists: tuple[dict[str, str], ...] = ()
    # Why the panel cannot be chosen at any project size; None when it can.
    panel_blocked: str | None = None
    # Date of the Arena boards the specialists were picked by; None when no ranking was used.
    panel_ranking_as_of: str | None = None
    panel_synthesizer: dict[str, str] | None = None


class LaunchSelectionError(ValueError):
    """A launch preflight failure with stable, machine-readable reason codes."""

    def __init__(
        self, codes: tuple[str, ...], synthesizer_provider: str | None = None, *,
        effort_changes: tuple[dict[str, str], ...] = (), suggested_lineup: WorkflowLineup | None = None,
    ) -> None:
        self.codes = codes
        self.effort_changes = effort_changes
        self.suggested_lineup = suggested_lineup
        detail = ", ".join(codes)
        if effort_changes:
            detail += " (" + "; ".join(
                f"{change['role']}: {change['before']} -> {change['after']}" for change in effort_changes
            ) + ")"
        if synthesizer_provider and any(code.startswith("synthesizer_") for code in codes):
            detail += f" (Synthesizer provider: {synthesizer_provider})"
        super().__init__(f"Launch selection rejected: {detail}")


def _ready_providers(snapshot: ReadinessSnapshot) -> tuple[str, ...]:
    """Keep input order and reject contradictory duplicate provider records."""
    grouped: dict[str, list[ProviderReadiness]] = {}
    for provider in snapshot.providers:
        grouped.setdefault(provider.provider_id, []).append(provider)
    return tuple(
        name for name, records in grouped.items()
        if name and all(p.provider_ready and p.credential_ready for p in records)
        and len({p.kind for p in records}) == 1
    )


def describe_unready_provider(
    provider: str, snapshot: ReadinessSnapshot, hints: Mapping[str, ProviderHint],
) -> ProviderReadinessIssue:
    """Describe a provider the caller has found unavailable."""
    hint = hints.get(provider, ProviderHint())
    if hint.api_key_env and not any(
        facts.provider_id == provider and facts.kind == "http" and facts.credential_ready
        for facts in snapshot.providers
    ):
        return {"provider": provider, "reason": "missing_key", "login_cmd": None, "api_key_env": hint.api_key_env}
    if hint.login_cmd:
        return {
            "provider": provider, "reason": "not_authenticated" if hint.installed else "not_installed",
            "login_cmd": hint.login_cmd, "api_key_env": None,
        }
    return {"provider": provider, "reason": "unknown", "login_cmd": None, "api_key_env": None}


def evaluate_role_readiness(
    cfg: BatonConfig,
    snapshot: ReadinessSnapshot,
    hints: Mapping[str, ProviderHint],
    *,
    model_overrides: dict[str, str] | None = None,
) -> RoleReadiness:
    """Evaluate a non-managed launch from its effective roles and one host snapshot."""
    ready = set(_ready_providers(snapshot))
    result = RoleReadiness()
    for name in cfg.roles:
        if name == "brainstorm_and_final_gate":
            continue
        if name == "conflict_resolver" and not cfg.policies.auto_resolve_merge_conflicts:
            continue
        role, provider = cfg.resolve_role(name, model_overrides=model_overrides)
        if provider is None or role.provider in ready:
            continue
        issue: RoleReadinessIssue = {"role": name, **describe_unready_provider(role.provider, snapshot, hints)}
        fallback = next((target.provider for target in role.fallback
                         if target.provider in cfg.providers and target.provider in ready), None)
        if fallback is None:
            result.not_ready.append(issue)
        else:
            result.warnings.append({**issue, "code": "role_fallback_only", "fallback": fallback})
    return result


def format_role_readiness_hint(entry: RoleReadinessIssue, *, locale: str = "en") -> str:
    """Render the same remediation for a blocked role or a fallback warning."""
    return format_provider_readiness_hint(entry, locale=locale, role=entry["role"])


def format_provider_readiness_hint(
    entry: ProviderReadinessIssue, *, locale: str = "en", role: str | None = None,
) -> str:
    provider, reason = entry["provider"], entry["reason"]
    zh = locale.lower().startswith("zh")
    subject = provider or ("此决策的服务商" if zh else "The provider for this decision")
    if role is not None:
        subject = f"{role} 的 {provider}" if zh else f"Role {role}'s {provider}"
    if reason == "not_installed":
        return f"{subject} 未安装" if zh else f"{subject} is not installed."
    if reason == "not_authenticated" and (cmd := entry["login_cmd"]):
        if cmd in ("dsh", "gemini", "agy"):
            return (f"{subject} 未登录：运行 `{cmd}` 并按提示登录" if zh else
                    f"{subject} is not signed in. Run `{cmd}` and follow the prompts to sign in.")
        return (f"{subject} 未登录：在终端运行 `{cmd}`" if zh else
                f"{subject} is not signed in. Run `{cmd}` in a terminal.")
    if reason == "missing_key" and (key := entry["api_key_env"]):
        return f"{subject} 缺少密钥：检查 {key}" if zh else f"{subject} is missing an API key. Check {key}."
    return (f"{subject} 不可用，请运行 `baton doctor` 检查" if zh else
            f"{subject} is unavailable. Run `baton doctor` to check.")


def _lineup_valid(lineup: WorkflowLineup | None, snapshot: ReadinessSnapshot) -> bool:
    if not isinstance(lineup, dict):
        return False
    roles, overrides = lineup.get("roles"), lineup.get("model_overrides")
    if not isinstance(roles, dict) or not roles or not isinstance(overrides, dict):
        return False
    if snapshot.required_roles is not None and set(roles) != set(snapshot.required_roles):
        return False
    ready = set(_ready_providers(snapshot))
    if any(not isinstance(role, str) or not role or not isinstance(provider, str) or provider not in ready
           for role, provider in roles.items()):
        return False
    for role, spec in overrides.items():
        if role not in roles or not isinstance(spec, str):
            return False
        provider, separator, model = spec.partition(":")
        base_model, at_sign, effort = model.partition("@")
        if not separator or provider != roles[role] or not base_model.strip() or (at_sign and not effort.strip()):
            return False
    if snapshot.implicit_model_targets is not None:
        known = set(snapshot.implicit_model_targets)
        if any(role not in overrides and (role, provider) not in known for role, provider in roles.items()):
            return False
    return True


def _missing_panelists(snapshot: ReadinessSnapshot) -> tuple[str, ...]:
    ready = set(_ready_providers(snapshot))
    return tuple(provider for provider in snapshot.panelist_providers if provider not in ready)


def _panel_errors(snapshot: ReadinessSnapshot) -> tuple[str, ...]:
    """Launch preflight: the engine skips failed specialists, so one ready panelist suffices."""
    if snapshot.panel_error:
        return (snapshot.panel_error,)
    ready = set(_ready_providers(snapshot))
    errors: list[str] = []
    synth_id = snapshot.synthesizer_provider
    synth = [p for p in snapshot.providers if p.provider_id == synth_id] if synth_id else []
    if not synth_id:
        errors.append("synthesizer_not_configured")
    elif not synth:
        errors.append("synthesizer_provider_unavailable")
    elif not all(p.provider_ready for p in synth):
        errors.append("synthesizer_provider_unavailable")
    elif not all(p.credential_ready for p in synth):
        errors.append("synthesizer_credentials_missing")
    elif synth_id not in ready:
        errors.append("synthesizer_provider_unavailable")
    if not any(provider in ready for provider in snapshot.panelist_providers):
        errors.append("panelist_unavailable")
    return tuple(errors)


def normalize_lineup(
    lineup: WorkflowLineup, catalog: tuple[model_catalog.ModelCatalogEntry, ...] | list | None,
) -> tuple[WorkflowLineup, tuple[dict[str, str], ...]]:
    """Run every model override through ``model_catalog.normalize_spec``; returns the legal lineup and
    what changed. Models the catalog cannot check are kept unchanged."""
    if not catalog or not isinstance(lineup, dict) or not isinstance(lineup.get("model_overrides"), dict):
        return lineup, ()
    fixed = deepcopy(lineup)
    changes: list[dict[str, str]] = []
    for role, spec in lineup["model_overrides"].items():
        if not isinstance(spec, str):
            continue
        result = model_catalog.normalize_spec_string(spec, catalog)
        if result["changed"]:
            fixed["model_overrides"][role] = result["spec"]
            changes.append({"role": role, "before": spec, "after": result["spec"], "reason": result["reason"]})
    return fixed, tuple(changes)


def validate_launch_selection(
    mode: WorkflowMode,
    readiness: ReadinessSnapshot,
    *,
    lineup: WorkflowLineup | None = None,
) -> None:
    """Reject an invalid selection by raising ``LaunchSelectionError``.

    This function performs no launch or host scan.  The caller must construct a
    fresh snapshot and invoke it before any run/daemon is created.  Supply the
    lineup to validate its role assignments and model provider prefixes too;
    omitting it checks the mode and panel preflight only.
    """
    errors: list[str] = []
    if mode not in ("interactive", "overnight", "panel"):
        errors.append("invalid_mode")
    if mode == "panel":
        errors.extend(_panel_errors(readiness))
    if lineup is not None and not _lineup_valid(lineup, readiness):
        errors.append("lineup_unavailable")
    effort_changes: tuple[dict[str, str], ...] = ()
    suggested: WorkflowLineup | None = None
    if lineup is not None and readiness.catalog:
        suggested, effort_changes = normalize_lineup(lineup, readiness.catalog)
        if effort_changes:
            errors.append("effort_not_allowed")
    if errors:
        raise LaunchSelectionError(
            tuple(errors), readiness.synthesizer_provider,
            effort_changes=effort_changes, suggested_lineup=suggested if effort_changes else None,
        )


def _repair_lineup(lineup: WorkflowLineup | None, snapshot: ReadinessSnapshot) -> WorkflowLineup | None:
    """Substitute ready providers in an externally supplied preferred lineup."""
    if not isinstance(lineup, dict) or not isinstance(lineup.get("roles"), dict):
        return None
    ready = _ready_providers(snapshot)
    if not ready or not lineup["roles"]:
        return None
    if snapshot.required_roles is not None and set(lineup["roles"]) != set(snapshot.required_roles):
        return None
    overrides = lineup.get("model_overrides")
    if not isinstance(overrides, dict):
        return None
    roles: dict[str, str] = {}
    models: dict[str, str] = {}
    for role, desired in lineup["roles"].items():
        if not isinstance(role, str) or not role or not isinstance(desired, str):
            return None
        spec = overrides.get(role)
        candidates = dict.fromkeys((desired, *ready))
        for chosen in candidates:
            if chosen not in ready:
                continue
            explicit = (isinstance(spec, str) and spec.startswith(f"{chosen}:")
                        and bool(spec.partition(":")[2].strip()))
            if not explicit and snapshot.implicit_model_targets is not None and (
                role, chosen
            ) not in snapshot.implicit_model_targets:
                continue
            roles[role] = chosen
            if explicit:
                models[role] = cast(str, spec)
            break
        else:
            return None
    repaired: WorkflowLineup = {"roles": roles, "model_overrides": models}
    return repaired if _lineup_valid(repaired, snapshot) else None


_REVIEW_SEPARATION_NOTE = "review_separation_milestone_reviewer_matches_writer"
_REVIEW_SEPARATION_INCOMPLETE_NOTE = "review_separation_preflight_incomplete"
_REVIEW_SEPARATION_REVIEW_ROLES = frozenset({
    "review", "reviewer", "micro_orchestrator", "milestone_reviewer",
})
_REVIEW_SEPARATION_EXEC_ROLES = frozenset({
    "exec", "execute", "executor", "critical_executor", "bulk_worker", "worker_node",
})


def _implicit_model_spec(readiness: ReadinessSnapshot, role: str, provider: str) -> str | None:
    return next((
        spec for item_role, item_provider, spec in readiness.implicit_model_specs
        if item_role == role and item_provider == provider
    ), None)


def _lineup_model_parts(
    lineup: WorkflowLineup, role: str, readiness: ReadinessSnapshot | None = None,
) -> tuple[str, str] | None:
    """Return the role's provider and model (with effort) from a lineup, if usable."""
    provider = lineup.get("roles", {}).get(role)
    if not isinstance(provider, str):
        return None
    overrides = lineup.get("model_overrides", {})
    if isinstance(overrides, dict) and role in overrides:
        spec = overrides[role]
    elif readiness is not None:
        spec = _implicit_model_spec(readiness, role, provider)
    else:
        spec = None
    if not isinstance(spec, str):
        return None
    spec_provider, model, effort = model_catalog.split_spec(spec, provider)
    if spec_provider != provider or not model.strip():
        return None
    return provider, f"{model}@{effort}" if effort else model


def _unresolved_separation_roles(
    lineup: WorkflowLineup, readiness: ReadinessSnapshot,
) -> list[str]:
    relevant = _REVIEW_SEPARATION_REVIEW_ROLES | _REVIEW_SEPARATION_EXEC_ROLES
    return [
        role for role in lineup.get("roles", {})
        if role in relevant and _lineup_model_parts(lineup, role, readiness) is None
    ]


def _recommendation_activation(
    lineup: WorkflowLineup, readiness: ReadinessSnapshot,
) -> tuple[review_separation.ActivationSnapshot, Sequence[model_catalog.ModelCatalogEntry]]:
    models = readiness.catalog or model_catalog.BUNDLED_MODELS
    candidates: dict[str, list[tuple[str, str]]] = {}
    for role in lineup.get("roles", {}):
        parts = _lineup_model_parts(lineup, role, readiness)
        if parts is not None:
            candidates[role] = [parts]
    ready = set(_ready_providers(readiness))
    providers_cfg = {provider.provider_id: {"ready": provider.provider_id in ready}
                     for provider in readiness.providers}
    activation = review_separation.compute_activation(
        candidates, models=models, providers_cfg=providers_cfg, subscription_only=False,
    )
    return activation, models


def _reviewer_conflicts(
    reviewer_key: str, activation: review_separation.ActivationSnapshot,
) -> list[review_separation.Conflict]:
    assignment = review_separation.Assignment(
        "milestone_reviewer", "milestone", "recommendation", reviewer_key, "milestone_reviewer",
    )
    conflicts: list[review_separation.Conflict] = []
    for writer in sorted(activation.exec_models):
        ledger = review_separation.WriterLedger([
            review_separation.WriterRecord("milestone", "recommendation", writer, "execute", True),
        ])
        conflicts.extend(review_separation.find_unsatisfiable(
            "default", activation, ledger, [assignment],
        ))
    return conflicts


def _reviewer_replacement(
    readiness: ReadinessSnapshot, models: Sequence[model_catalog.ModelCatalogEntry],
    blocked: frozenset[str],
) -> tuple[str, str] | None:
    catalog = model_catalog.ensure_resolved(list(models))
    ready = _ready_providers(readiness)
    ready_set = set(ready)
    for recommendation in model_catalog.TIER_RECOMMENDATIONS["L1"]:
        for provider in recommendation["providers"]:
            if provider not in ready_set:
                continue
            model = model_catalog.latest_in_line(provider, recommendation["model"], catalog)
            entry = model_catalog.find_catalog_model(provider, model, catalog)
            if entry is None or not model_catalog.is_auto_adoptable(provider, entry):
                continue
            key = model_catalog.canonical_model_key(provider, model, models=catalog)
            if key in blocked:
                continue
            spec = model_catalog.normalize_spec(provider, model, recommendation["effort"], catalog)["spec"]
            return provider, spec
    for provider in ready:
        offered = sorted(
            (entry for entry in catalog
             if provider in entry["providers"] and model_catalog.is_auto_adoptable(provider, entry)),
            key=lambda entry: (entry["rank"], entry["id"]),
        )
        for entry in offered:
            if model_catalog.canonical_model_key(provider, entry["id"], models=catalog) in blocked:
                continue
            spec = model_catalog.normalize_spec(provider, entry["id"], "", catalog)["spec"]
            return provider, spec
    return None


def _preflight_review_separation(
    lineup: WorkflowLineup, readiness: ReadinessSnapshot, *, preserve_custom: bool = False,
) -> tuple[WorkflowLineup, str | None]:
    if "milestone_reviewer" not in lineup.get("roles", {}):
        return lineup, None
    if _unresolved_separation_roles(lineup, readiness):
        return lineup, _REVIEW_SEPARATION_INCOMPLETE_NOTE
    activation, models = _recommendation_activation(lineup, readiness)
    reviewer = _lineup_model_parts(lineup, "milestone_reviewer", readiness)
    if reviewer is None:
        return lineup, _REVIEW_SEPARATION_INCOMPLETE_NOTE
    provider, model = reviewer
    reviewer_key = review_separation.identity_key(provider, model, models=models)
    has_conflict = (
        bool(_reviewer_conflicts(reviewer_key, activation))
        if activation.active
        else (reviewer_key in activation.exec_models and _reviewer_replacement(readiness, models, activation.exec_models) is not None)
    )
    if not has_conflict:
        return lineup, None
    if preserve_custom:
        return lineup, _REVIEW_SEPARATION_NOTE
    replacement = _reviewer_replacement(readiness, models, activation.exec_models)
    if replacement is None:
        return lineup, _REVIEW_SEPARATION_NOTE
    new_provider, new_spec = replacement
    updated = deepcopy(lineup)
    updated["roles"]["milestone_reviewer"] = new_provider
    updated["model_overrides"]["milestone_reviewer"] = new_spec
    return updated, None


SizeBasis = Literal["model", "estimated"]
_BULLET = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+\S")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_PLACEHOLDER_AREA = "Implementation areas are chosen during planning."


def _section_bullets(rfc_markdown: str) -> dict[str, int]:
    """Count list items under each lower-cased ``## `` heading, ignoring fenced code."""
    counts: dict[str, int] = {}
    current: str | None = None
    fence: str | None = None
    for line in rfc_markdown.splitlines():
        match = _FENCE.match(line)
        if fence is not None:
            if match and match.group(1).startswith(fence):
                fence = None
            continue
        if match:
            fence = match.group(1)
            continue
        if line.startswith("## "):
            current = line[3:].strip().lower()
            counts.setdefault(current, 0)
        elif current is not None and _BULLET.match(line) and _PLACEHOLDER_AREA not in line:
            counts[current] += 1
    return counts


def estimate_project_size(rfc_markdown: str, *, repo_is_empty: bool) -> ProjectSize:
    """Deterministic size from the blueprint when the model gave none.

    Six or more goals or deliverable areas is large; at most two of each in an existing
    project is small; everything else, including a project started from an empty folder
    or a draft without goals, is medium.
    """
    counts = _section_bullets(rfc_markdown)
    if "goals" not in counts:
        return "medium"
    goals = counts["goals"]
    areas = counts.get("architecture & deliverables", 0)
    if goals >= 6 or areas >= 6:
        return "large"
    if goals <= 2 and areas <= 2 and not repo_is_empty:
        return "small"
    return "medium"


def _base_lineup(
    previous: WorkflowLineup | None, readiness: ReadinessSnapshot,
) -> tuple[WorkflowLineup | None, bool]:
    """Reuse a ready team from the same budget (legacy teams count as balanced)."""
    if (isinstance(previous, dict) and previous.get("budget", "balanced") == readiness.budget_profile
            and _lineup_valid(previous, readiness)):
        return {"roles": dict(previous["roles"]), "model_overrides": dict(previous["model_overrides"])}, False
    candidate = readiness.default_lineup
    if _lineup_valid(candidate, readiness):
        return deepcopy(candidate), False
    return _repair_lineup(candidate, readiness), True


def recommend_workflow(
    size: ProjectSize | None,
    readiness: ReadinessSnapshot,
    *,
    previous_lineup: WorkflowLineup | None = None,
    size_basis: SizeBasis | None = None,
) -> DetailedWorkflowRecommendation:
    """Recommend a workflow without I/O, clocks, random choices, or mutation.

    ``previous_lineup`` is the team confirmed in setup (or the last saved team). Flagged
    ``customized`` and still ready, it is kept as is; otherwise small projects get the lean
    team and medium/large select a team for the current budget. Large recommends the panel
    only when the Synthesizer and every panelist are ready. ``explanation_codes`` are ordered: size and its basis, the
    arrangement (always present), then notes such as fallbacks or substitutions.
    ``preset`` is always None: presets never changed how a Guided run works.
    """
    known = size in ("small", "medium", "large")
    normalized: ProjectSize = cast(ProjectSize, size) if known else "medium"
    if not known:
        size_code = "size_defaulted_to_medium"
    else:
        size_code = "size_estimated" if size_basis == "estimated" else "size_from_model"
    prior_size = previous_lineup.get("size") if isinstance(previous_lineup, dict) else None
    size_changed = prior_size != normalized if prior_size in ("small", "medium", "large") else None

    notes: list[str] = []
    missing = _missing_panelists(readiness) if normalized == "large" else ()
    if normalized == "large":
        notes.extend(_panel_errors(readiness))
        if missing and "panelist_unavailable" not in notes:
            notes.append("panelist_not_ready")
    mode: WorkflowMode = "panel" if normalized == "large" and not notes else "overnight"

    # A saved team with an effort its tool does not offer is corrected first (the model is never changed).
    effort_changes: tuple[dict[str, str], ...] = ()
    if isinstance(previous_lineup, dict) and readiness.catalog:
        previous_lineup, effort_changes = normalize_lineup(previous_lineup, readiness.catalog)
        if effort_changes:
            notes.append("effort_adjusted")
    custom = isinstance(previous_lineup, dict) and previous_lineup.get("customized") is True
    kept = custom and _lineup_valid(previous_lineup, readiness)
    repaired = False
    if kept:
        lineup = deepcopy(previous_lineup)
        arrangement = "custom_lineup_kept"
    else:
        lineup, repaired = _base_lineup(previous_lineup, readiness)
        if normalized == "small":
            arrangement = "small_eco"
            if _lineup_valid(readiness.eco_lineup, readiness):
                lineup = deepcopy(readiness.eco_lineup)
                repaired = False
            elif lineup is not None:
                notes.append("eco_model_unavailable")
        elif mode == "panel":
            arrangement = "large_panel"
        else:
            arrangement = "large_relay" if normalized == "large" else "medium_relay"
        if lineup is not None:
            lineup["size"] = normalized
            lineup["budget"] = readiness.budget_profile
    if lineup is not None and readiness.chosen_roles and (not kept or lineup.get("remembered")):
        lineup["roles"].update({role: spec.partition(":")[0] for role, spec in readiness.chosen_roles.items()})
        lineup["model_overrides"].update(readiness.chosen_roles)
        notes.append("project_roles_kept")

    substitutions: list[ProviderSubstitution] = []
    preferred = readiness.preferred_lineup or readiness.default_lineup
    if lineup is not None and repaired and isinstance(preferred, dict) and isinstance(preferred.get("roles"), dict):
        ready = set(_ready_providers(readiness))
        for role, chosen in lineup["roles"].items():
            original = preferred["roles"].get(role)
            if isinstance(original, str) and original != chosen and original not in ready:
                substitutions.append(ProviderSubstitution(role, original, chosen))
    if substitutions:
        notes.append("provider_substituted")
    if lineup is not None:
        lineup, separation_note = _preflight_review_separation(
            lineup, readiness, preserve_custom=kept or "milestone_reviewer" in readiness.chosen_roles)
        if separation_note is not None:
            notes.append(separation_note)
    if lineup is None:
        notes.append("no_ready_provider" if not _ready_providers(readiness) else "lineup_unavailable")

    reasons = (size_code, arrangement, *dict.fromkeys(notes))
    panel_plan = readiness.panel_plan or {}
    synth_provider = panel_plan.get("synthesizer_provider")
    synth_model = panel_plan.get("synthesizer_model")
    panel_synthesizer = (
        {"provider": synth_provider, "model": synth_model}
        if mode == "panel" and synth_provider and synth_model else None
    )
    return DetailedWorkflowRecommendation(
        mode=mode, preset=None, lineup=lineup, size=normalized,
        reason_code=arrangement, explanation_key=f"workflow.{arrangement}", fallback=bool(notes),
        size_changed=size_changed, explanation_codes=reasons, substitutions=tuple(substitutions),
        missing_panelists=missing, effort_changes=effort_changes, panelists=readiness.panel_members,
        panel_blocked=readiness.panel_error,
        panel_ranking_as_of=panel_plan.get("ranking_as_of"), panel_synthesizer=panel_synthesizer,
    )


def plan_flow(size: str | None, mode: str, rfc_markdown: str, *, lean_flow: bool = True) -> tuple[PlanFlow, str]:
    """The plan flow a run uses and why; the engine and the recommendation both decide with this.

    Only a small run whose RFC has a verification command the milestone gate can run as written
    skips planning ("lean": one task for critical_executor, those commands as the milestone gate).
    Runs that are not small, panel runs, runs with the lean flow switched off and RFCs without
    such a command use the full flow.
    """
    if size != "small":
        return "full", "size_not_small"
    if mode == "panel":
        return "full", "panel_mode"
    if not lean_flow:
        return "full", "lean_flow_off"
    if not extract_verification_commands(rfc_markdown):
        return "full", "no_verification_command"
    return "lean", "small_rfc_has_verification"


def _http_configured(provider: ProviderConfig) -> bool:
    try:
        url = urlsplit(provider.base_url.strip())
        return bool(url.scheme in ("http", "https") and url.hostname and url.port != 0
                    and not any(char.isspace() for char in provider.base_url))
    except ValueError:
        return False


_matches_driver = cli_registry._matches_driver


def _installed_cli(entry: cli_registry.CliScanEntry) -> bool:
    return entry["status"] in ("ready", "installed_unauthenticated") and bool(entry["binary_path"])


def rescan_auth_decision(
    payload: Mapping[str, object], repo_path: Path, cfg: BatonConfig, credentials_path: Path | None = None,
) -> ProviderReadinessIssue | None:
    """Check one decision's opening event. None means approval can proceed."""
    if payload.get("reason") != "auth_expired":
        return None
    name = payload.get("provider")
    if not isinstance(name, str):
        name = ""
    provider = cfg.providers.get(name)
    unknown: ProviderReadinessIssue = {"provider": name, "reason": "unknown", "login_cmd": None, "api_key_env": None}
    if provider is None:
        return unknown
    if provider.type == "http":
        key = provider.api_key_env or None
        if key and credentials.list_present_provider_keys((key,), credentials_path):
            return None
        return {"provider": name, "reason": "missing_key", "login_cmd": None, "api_key_env": key}
    if provider.type != "cli":
        return unknown

    registry = cli_registry.load_cli_registry()
    driver_provider_ids = {driver["id"]: cli_registry._driver_provider_ids(driver) for driver in registry["drivers"]}
    registered = [driver for driver in registry["drivers"] if name in driver_provider_ids[driver["id"]]]
    if not registered:
        # Custom tools use the same bounded check as the launch preflight.
        probe = credentials.probe_role_or_provider(cfg, provider=name, credentials_path=credentials_path)
        return None if probe["ok"] else unknown
    drivers = {driver["id"]: driver for driver in registered if _matches_driver(provider, driver)}
    if not drivers:
        return unknown
    scan = cli_registry.rescan_drivers(
        tuple(drivers), repo_path, cfg, credentials.default_credentials_path(credentials_path), registry=registry,
    )
    installed = [entry for entry in scan["drivers"] if _installed_cli(entry)]
    if any(entry["status"] == "ready" for entry in installed):
        keys = set(scan["http_api_keys_present"])
        if credentials.provider_keys_ready(name, keys, credentials.read_dsh_credential_refs(), provider.env):
            return None
        required = credentials.provider_required_keys(name) or ()
        missing_key = next((key for key in required if key not in keys and not provider.env.get(key)), None)
        return {"provider": name, "reason": "missing_key", "login_cmd": None, "api_key_env": missing_key}
    login_driver = drivers[installed[0]["id"]] if installed else next(iter(drivers.values()))
    return {
        "provider": name, "reason": "not_authenticated" if installed else "not_installed",
        "login_cmd": " ".join(login_driver["login_cmd"]) or None, "api_key_env": None,
    }


def rescan_open_auth_decision(
    store: StateStore, run_id: str, repo_path: Path, cfg: BatonConfig, decision_id: str | None = None,
) -> ProviderReadinessIssue | None:
    """Recheck the provider of the decision about to be approved: the named one, or the only one open."""
    targets = [row["decision_id"] for row in store.list_open_decisions(run_id)
               if decision_id is None or row["decision_id"] == decision_id]
    if len(targets) != 1:
        return None  # Nothing to check, or the store refuses the answer for not naming one.
    return rescan_auth_decision(store.waiting_decision_payloads(run_id).get(targets[0], {}), repo_path, cfg)


def provider_hints(
    snapshot: ReadinessSnapshot,
    scan: cli_registry.CliScanResult,
    cfg: BatonConfig,
    *,
    registry: cli_registry.CliRegistry | None = None,
    dsh_refs: Iterable[str] | None = None,
) -> dict[str, ProviderHint]:
    """Attach remediation details using the same driver matching as the snapshot.

    For a missing CLI, the first registered recipe identifies its tool. HTTP
    key presence and custom CLI availability carry no verified login status.
    An installed CLI whose required keys are not in place (the snapshot's
    ``credentials.provider_keys_ready`` rule) names the first missing key in
    ``api_key_env``; ``dsh_refs`` defaults to the key names in DSH's credential file.
    """
    drivers = (registry or cli_registry.load_cli_registry())["drivers"]
    driver_provider_ids = {driver["id"]: cli_registry._driver_provider_ids(driver) for driver in drivers}
    entries = {entry["id"]: entry for entry in scan["drivers"] if _installed_cli(entry)}
    available = {facts.provider_id for facts in snapshot.providers if facts.provider_ready}
    keys = set(scan["http_api_keys_present"])
    refs: frozenset[str] | None = None if dsh_refs is None else frozenset(dsh_refs)
    hints: dict[str, ProviderHint] = {}
    for name, provider in cfg.providers.items():
        if provider.type == "http":
            hints[name] = ProviderHint(installed=name in available, api_key_env=provider.api_key_env or None)
            continue
        registered = [driver for driver in drivers if name in driver_provider_ids[driver["id"]]] if provider.type == "cli" else []
        if not registered:
            hints[name] = ProviderHint(installed=name in available)
            continue
        matching = [driver for driver in registered if _matches_driver(provider, driver)]
        installed = [driver for driver in matching if driver["id"] in entries]
        login_driver = (installed or matching or registered)[0]
        missing_key = None
        required = credentials.provider_required_keys(name) if installed else None
        if installed and required:
            if refs is None:
                refs = credentials.read_dsh_credential_refs()
            if not credentials.provider_keys_ready(name, keys, refs, provider.env):
                missing_key = next((key for key in required if key not in keys and not provider.env.get(key)), None)
        hints[name] = ProviderHint(
            auth_verified=any(entries[driver["id"]]["status"] == "ready"
                              and entries[driver["id"]].get("auth_verified", False) for driver in installed),
            installed=bool(installed),
            login_cmd=" ".join(login_driver["login_cmd"]),
            api_key_env=missing_key,
        )
    return hints


def _host_lineup(
    cfg: BatonConfig, scan: cli_registry.CliScanResult, providers: tuple[ProviderReadiness, ...],
) -> WorkflowLineup | None:
    ready = set(_ready_providers(ReadinessSnapshot(providers)))
    if not ready or not cfg.roles:
        return None
    registry_lineup = cli_registry.build_recommended_lineup(scan, cfg)["roles"]
    roles: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for name, role in cfg.roles.items():
        candidates = (role.provider, *(target.provider for target in role.fallback),
                      registry_lineup.get(name, ""), *cfg.providers)
        for provider in dict.fromkeys(candidates):
            if provider not in ready:
                continue
            model = _configured_override(cfg, name, provider)
            if model is not None:
                roles[name], overrides[name] = provider, model
                break
        else:
            return None
    return {"roles": roles, "model_overrides": overrides}


def _configured_override(cfg: BatonConfig, role: str, provider: str) -> str | None:
    try:
        override = cli_registry.lineup_model_overrides({role: provider}, cfg).get(role)
    except ValueError:
        return None
    model = override if override is not None else f"{provider}:{cfg.roles[role].model}"
    return model if model.partition(":")[2].strip() else None


# Execution effort for a small project's single worker model: its default, but no higher than this.
_LEAN_EFFORT_CAP = "high"
_EFFORT_RANK = {effort["id"]: index for index, effort in enumerate(model_catalog.EFFORT_LEVELS)}


def _lean_execution_effort(pick: dict[str, str], models: Sequence[model_catalog.ModelCatalogEntry]) -> str:
    entry = model_catalog.find_catalog_model(pick["provider"], pick["model"], models)
    if entry is None:
        return pick["effort"]
    preferred = entry.get("provider_defaults", {}).get(pick["provider"]) or entry["default_effort"]
    if _EFFORT_RANK.get(preferred, 0) > _EFFORT_RANK[_LEAN_EFFORT_CAP]:
        preferred = _LEAN_EFFORT_CAP
    return model_catalog.legal_default_effort(preferred, model_catalog.allowed_efforts(entry, pick["provider"]))


def _tiered_lineup(
    cfg: BatonConfig, providers: tuple[ProviderReadiness, ...], models: Sequence[model_catalog.ModelCatalogEntry],
    *, lean: bool = False, budget: str = "balanced",
) -> WorkflowLineup | None:
    """Catalog picks over ready providers, shifting the role tiers by budget.

    ``lean`` (small projects) uses two models: every planning/review role (L0, L1) shares the L1 pick,
    and every execution role shares the standard-tier (L2) pick, because one worker carries more of the
    work, at its default effort capped at high.
    """
    ready = list(_ready_providers(ReadinessSnapshot(providers)))
    if not ready or not cfg.roles:
        return None
    models = model_catalog.ensure_resolved(models)
    normalized_budget = _normalize_budget(budget)
    shift = _BUDGET_TIER_SHIFT[normalized_budget]
    roles: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for name in cfg.roles:
        tier = model_catalog.ROLE_TIERS.get(name, "L2")
        execution = tier in ("L2", "L3")
        if lean:
            tier = "L2" if execution else "L1"
        else:
            tier = shift.get(tier, tier)
        pick = model_catalog.recommend_role_assignment(name, ready, models, tier=tier)
        if pick is None:
            return None
        effort = _lean_execution_effort(pick, models) if lean and execution and pick["model"] else pick["effort"]
        if pick["model"]:
            spec: str | None = f"{pick['provider']}:{pick['model']}" + (f"@{effort}" if effort else "")
        else:
            spec = _configured_override(cfg, name, pick["provider"])
        if spec is None:
            return None
        roles[name], overrides[name] = pick["provider"], spec
    lineup: WorkflowLineup = {"roles": roles, "model_overrides": overrides}
    if not lean:
        lineup["budget"] = normalized_budget
    return lineup


# Role settings baton.example.toml ships (first) or once shipped. A role that still has one was not chosen by the user.
SHIPPED_ROLE_SPECS = {
    "brainstorm_and_final_gate": ("agy_sub:gemini-4-carbon@medium", "host_native:gemini-4-neon-high",
                                  "gemini_sub:gemini-2.5-pro"),
    "tactical_planner": ("claude_sub:opus@high", "claude_sub:fable@high", "claude_sub:fable-5.2-high"),
    "milestone_reviewer": ("claude_sub:opus@high", "claude_sub:opus-5.5-high"),
    "micro_orchestrator": ("codex_sub:gpt-6.2-sol@high", "codex_sub:gpt-6.2-astra@xhigh", "codex_sub:6.2-astra-xhigh"),
    "critical_executor": ("codex_sub:gpt-6.2-sol@max", "codex_sub:6.2-sol-max"),
    "bulk_worker": ("opencode_cli:deepseek-v4.1-flash@max", "dsh_opencode:deepseek-v4.1-flash@max",
                    "dsh_opencode:deepseek-flash-v4.1-max"),
}


def role_defaults(cfg: BatonConfig) -> dict[str, str]:
    """What putting a role back writes: the shipped setting it still has, or the newest one whose provider this project has."""
    defaults = {}
    for name, role in cfg.roles.items():
        own = f"{role.provider}:{role.model}"
        usable = [spec for spec in SHIPPED_ROLE_SPECS.get(name, ())
                  if spec.partition(":")[0] in (*cfg.providers, "host_native")]
        if usable:
            defaults[name] = own if own in usable else usable[0]
    return defaults


def can_do_role(cfg: BatonConfig, role: str, spec: str) -> bool:
    """Whether the engine gives the role's work to this model, or to any model of a provider named alone."""
    name, _, model = spec.partition(":")
    provider = cfg.providers[name]
    if role in ("critical_executor", "bulk_worker"):
        return provider.type != "http"  # it cannot edit files
    # A tool with a read-only mode can review. That spares looking for each one on this computer.
    if role not in ("milestone_reviewer", "micro_orchestrator") or not model and read_only_cli_flags(provider):
        return True
    return not review_separation._review_refusal(f"{name}:{model or 'any'}", provider, False)


def chosen_role_specs(cfg: BatonConfig, ready: Iterable[str], catalog: Sequence[model_catalog.ModelCatalogEntry]) -> dict[str, str]:
    """The built-in roles whose project setting the user changed, as their ready tool takes them, if it can do the work.

    A recommendation lays them over its team every time and nothing else stores them: the team remembered
    from the last run serves every project, and a role put back to its default must stop counting at once.
    """
    ready_set = set(ready)
    specs = {name: f"{role.provider}:{model}" for name, role in cfg.roles.items()
             if role.provider in ready_set and (model := role.model.strip().rstrip("@"))}
    changed = {name: model_catalog.normalize_spec_string(spec, catalog)["spec"] for name, spec in specs.items()
               if spec not in SHIPPED_ROLE_SPECS.get(name, (spec,))}
    return {name: spec for name, spec in changed.items() if can_do_role(cfg, name, spec)}


def build_readiness_snapshot(
    repo_path: Path,
    cfg: BatonConfig,
    credentials_path: Path | None = None,
    *,
    scan_result: cli_registry.CliScanResult | None = None,
    models: Sequence[model_catalog.ModelCatalogEntry] | None = None,
    panel_ranking: Mapping[str, Any] | None = None,
    scan_max_age_sec: float = 0.0,
    dsh_refs: Iterable[str] | None = None,
    facts_only: bool = False,
) -> ReadinessSnapshot:
    """Read config, local credential/CLI scan, presets, and effective panel settings.

    Passing an existing scan avoids running another registry scan. Unregistered
    CLI providers use the existing bounded provider probe, at most four at a time. These checks do not
    install or log in. Snapshot contents never include credential values.
    ``models`` is the model catalog the setup step shows; the bundled one by default.
    ``panel_ranking`` is the cached Arena ranking (``panel_ranking.read_panel_ranking``); None picks the
    panel in catalog order. ``scan_max_age_sec`` lets the registry scan reuse a recent result.
    A registered CLI provider is ready only with its required keys in place
    (``credentials.provider_keys_ready``); ``dsh_refs`` defaults to the key names in DSH's credential file.
    ``facts_only`` stops at ``providers``, ``catalog`` and ``chosen_roles``: no panel or lineup is worked out.
    """
    registry = cli_registry.load_cli_registry()
    driver_provider_ids = {driver["id"]: cli_registry._driver_provider_ids(driver) for driver in registry["drivers"]}
    scan = scan_result if scan_result is not None else cli_registry.scan_host_clis(
        repo_path, cfg, credentials_path, registry=registry, max_age_sec=scan_max_age_sec,
    )
    entries = {entry["id"]: entry for entry in scan["drivers"]}
    keys = set(scan["http_api_keys_present"])
    refs = frozenset(credentials.read_dsh_credential_refs() if dsh_refs is None else dsh_refs)
    # Custom CLI providers have no registry driver. Use the normal provider check; never use this
    # fallback to bypass a known driver's authentication or configured binary mismatch.
    registered = {name for names in driver_provider_ids.values() for name in names}
    custom = [name for name, provider in cfg.providers.items() if provider.type == "cli" and name not in registered]
    probes: dict[str, credentials.ProbeResult] = {}
    if custom:
        with ThreadPoolExecutor(max_workers=min(4, len(custom))) as pool:
            probes = dict(zip(custom, pool.map(
                lambda name: credentials.probe_role_or_provider(cfg, provider=name, credentials_path=credentials_path), custom,
            ), strict=True))
    providers: list[ProviderReadiness] = []
    for name, provider in cfg.providers.items():
        if provider.type == "http":
            providers.append(ProviderReadiness(name, "http", _http_configured(provider),
                                               bool(provider.api_key_env and provider.api_key_env in keys)))
        elif name in probes:
            ok = bool(probes[name]["ok"])
            providers.append(ProviderReadiness(name, "cli", ok, ok))
        elif provider.type == "cli":
            matched = [entries[driver["id"]] for driver in registry["drivers"]
                       if name in driver_provider_ids[driver["id"]] and _matches_driver(provider, driver)
                       and driver["id"] in entries]
            installed = any(_installed_cli(entry) for entry in matched)
            authenticated = any(entry["status"] == "ready" and bool(entry["binary_path"]) for entry in matched) \
                and credentials.provider_keys_ready(name, keys, refs, provider.env)
            providers.append(ProviderReadiness(name, "cli", installed, authenticated))
    provider_tuple = tuple(providers)
    catalog = model_catalog.ensure_resolved(list(models) if models is not None else list(model_catalog.BUNDLED_MODELS))
    ready = _ready_providers(ReadinessSnapshot(provider_tuple))
    facts = ReadinessSnapshot(provider_tuple, catalog=tuple(catalog), chosen_roles=chosen_role_specs(cfg, ready, catalog))
    if facts_only:
        return facts
    settings, panel_error, plan = resolve_panel(cfg, ready, catalog, panel_ranking)
    panelists = tuple(dict.fromkeys(
        member.provider for member in settings.members if member.provider and member.model.strip()
    ))
    preferred: WorkflowLineup = {"roles": {name: role.provider for name, role in cfg.roles.items()}, "model_overrides": {}}
    budget = _normalize_budget(cfg.policies.budget_profile)
    default_lineup = _tiered_lineup(cfg, provider_tuple, catalog, budget=budget)
    if default_lineup is None:
        default_lineup = _host_lineup(cfg, scan, provider_tuple)
        if default_lineup is not None:
            default_lineup["budget"] = budget
    implicit_models = tuple(
        (role, provider, spec)
        for role in cfg.roles for provider in cfg.providers
        if (spec := _configured_override(cfg, role, provider)) is not None
    )
    return replace(
        facts,
        default_lineup=default_lineup,
        panelist_providers=panelists,
        panel_members=() if panel_error else tuple(
            {"id": member.id, "perspective": member.perspective, "provider": member.provider, "model": member.model}
            for member in settings.members if member.provider and member.model.strip()
        ),
        panel_error=panel_error,
        panel_plan=plan,
        synthesizer_provider=settings.synthesizer_provider if settings.synthesizer_model.strip() else None,
        eco_lineup=_tiered_lineup(cfg, provider_tuple, catalog, lean=True),
        preferred_lineup=preferred,
        required_roles=tuple(cfg.roles),
        budget_profile=budget,
        implicit_model_targets=tuple((role, provider) for role, provider, _ in implicit_models),
        implicit_model_specs=implicit_models,
    )

"""Deterministic routing and escalation over a configured model catalog."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Literal

from .config import (
    ALLOWED_BUDGET_PROFILES as ALLOWED_BUDGET_PROFILES,
    BatonConfig,
    CostTier,
    ModelCapability,
    ProviderConfig,
    RoleConfig,
    _role_targets,
    _validate_budget_profile,
)
from .model_speed import split_speed, with_speed
from .schemas import SchemaValidationError, TaskSpec, TaskTier

if TYPE_CHECKING:
    from . import review_repair as rr


_BUDGET_PREFERENCES: dict[tuple[str, TaskTier], tuple[tuple[CostTier, ...], str]] = {
    ("eco", TaskTier.ROUTINE): (("eco", "standard", "flagship"), "low"),
    ("eco", TaskTier.CRITICAL): (("standard", "flagship", "eco"), "high"),
    ("balanced", TaskTier.ROUTINE): (("standard", "eco", "flagship"), "high"),
    ("balanced", TaskTier.CRITICAL): (("flagship", "standard", "eco"), "max"),
    ("max_quality", TaskTier.ROUTINE): (("flagship", "standard", "eco"), "max"),
    ("max_quality", TaskTier.CRITICAL): (("flagship", "standard", "eco"), "max"),
}
_EFFORT_ORDER = ("", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def parse_model_spec(
    spec: str, default_provider: str, known_providers: Iterable[str]
) -> tuple[str, str]:
    """Split a known provider prefix and preserve the model spec verbatim."""
    prefix, separator, model = spec.partition(":")
    if separator and prefix in known_providers:
        return prefix, model
    return default_provider, spec


def _find_capability(
    catalog: list[ModelCapability], provider: str, model: str
) -> ModelCapability | None:
    exact = next((cap for cap in catalog if (cap.provider, cap.model) == (provider, model)), None)
    base_model, _, effort = split_speed(model)[0].partition("@")
    if exact is not None or not effort:
        return exact
    return next(
        (
            cap for cap in catalog
            if cap.provider == provider and cap.model.partition("@")[0] == base_model
            and effort in cap.efforts
        ),
        None,
    )


def _with_role_speed(role: RoleConfig | None, provider: str, model: str) -> str:
    """A planner's spec without a speed takes the speed the task's role sets for that same model."""
    if role is None or split_speed(model)[1]:
        return model
    base_model = model.partition("@")[0]
    for target_provider, target_model in _role_targets(role):
        target_spec, speed = split_speed(target_model)
        if speed and target_provider == provider and target_spec.partition("@")[0] == base_model:
            return with_speed(model, speed)
    return model


def resolve_task_allocation(
    task: TaskSpec,
    cfg: BatonConfig,
    catalog: list[ModelCapability],
    budget_profile: str | None = None,
    *, execution_only: bool = False,
) -> tuple[str, str, str]:
    """Resolve a task to a ready provider, model spec, and decision reason.

    A ready pin takes precedence. With multiple ready providers, a ready
    planner assignment is preserved. Otherwise balanced follows ready role
    targets and eco or max_quality ranks candidates by cost tier. With one
    ready provider, the chosen model uses the requested effort when available.

    An empty catalog uses the first configured role fallback or the role default.
    A nonempty catalog with no ready candidates raises ValueError.
    """
    profile = _validate_budget_profile(cfg.policies.budget_profile if budget_profile is None else budget_profile)
    role = cfg.roles.get(task.assignee_role)
    if not catalog:
        if role is not None:
            for fallback in role.fallback:
                if fallback.provider in cfg.providers and fallback.model.strip():
                    return fallback.provider, fallback.model, "Model catalog is empty. Using configured role fallback."
        role, _ = cfg.resolve_role(task.assignee_role)
        return role.provider, role.model, "Model catalog is empty. Using configured role default."

    configured = [cap for cap in catalog if cap.provider in cfg.providers]
    ready = [cap for cap in configured if cap.ready]
    if not ready:
        raise ValueError(f"No ready models in the catalog for task '{task.id}'.")
    single_provider = len({cap.provider for cap in ready}) == 1

    preferred: tuple[str, str, ModelCapability] | None = None
    correction = ""
    if task.assigned_model:
        default_provider = role.provider if role is not None else ready[0].provider
        provider, model = parse_model_spec(task.assigned_model, default_provider, cfg.providers)
        capability = _find_capability(configured, provider, model)
        if capability is None:
            correction = f"Assigned model {task.assigned_model!r} is unknown or has unsupported effort. "
        elif not capability.ready:
            correction = f"Assigned model {task.assigned_model!r} is offline. "
        elif task.pinned:
            model = _with_role_speed(role, provider, model)
            return provider, model, f"Honored ready pinned assignment {task.assigned_model!r}."
        elif not single_provider:
            model = _with_role_speed(role, provider, model)
            return provider, model, f"Kept ready planner assignment {task.assigned_model!r}."
        else:
            preferred = provider, _with_role_speed(role, provider, model), capability

    if preferred is None and role is not None:
        for provider, model in _role_targets(role):
            capability = _find_capability(configured, provider, model)
            if capability is not None and capability.ready:
                preferred = provider, model, capability
                break

    cost_order, effort = _BUDGET_PREFERENCES[profile, task.tier]
    # Keep provider-count semantics and explicit planner choices, but a budget
    # preference cannot grant another role's model permission to edit files.
    candidates = ready
    if execution_only:
        targets = set(_role_targets(role)) if role else set()
        candidates = [cap for cap in ready if (cap.provider, cap.model) in targets]
        if not candidates:
            if preferred is None:
                raise ValueError("No authorized execution model")
            candidates = [preferred[2]]
    best = min(candidates, key=lambda cap: cost_order.index(cap.cost_tier))
    prioritize_cost = profile == "max_quality" or (profile == "eco" and not single_provider)
    if preferred is not None and (not prioritize_cost or preferred[2].cost_tier == best.cost_tier):
        provider, model, _ = preferred
    else:
        provider, model = best.provider, best.model

    if single_provider:
        effort_model = with_speed(f"{model.partition('@')[0]}@{effort}", split_speed(model)[1])
        capability = _find_capability(configured, provider, effort_model)
        if capability is not None and capability.ready:
            model = effort_model

    return provider, model, f"{correction}Selected {provider}:{model} for {profile} {task.tier} allocation."


def compute_step_up_target(
    current_provider: str,
    current_model: str,
    cfg: BatonConfig,
    catalog: list[ModelCapability],
    attempt: int = 1,
) -> tuple[str, str] | None:
    """Return the attempt-th ready rung above the current target, counting from one.

    Increase effort on the same model first. Follow with the first configured
    flagship in catalog order, then the distinct critical executor target.
    A model already at the flagship or critical rung can still increase its
    effort. Cross-model escalation never revisits a rung.
    """
    if attempt < 1:
        raise ValueError("Step-up attempt must be at least 1.")

    configured = [cap for cap in catalog if cap.provider in cfg.providers]
    current_spec, speed = split_speed(current_model)
    base_model, _, effort = current_spec.partition("@")
    current_base = current_provider, base_model
    # A spec without an effort runs at the CLI's own default, so the ladder starts above medium.
    floor = effort or "medium"
    rungs: list[tuple[str, str]] = []
    for higher_effort in _higher_efforts(floor):
        model = with_speed(f"{base_model}@{higher_effort}", speed)
        capability = _find_capability(configured, current_provider, model)
        if capability is not None and capability.ready:
            rungs.append((current_provider, model))

    critical_role = cfg.roles.get("critical_executor")
    critical_base = None
    if critical_role is not None:
        critical_base = critical_role.provider, critical_role.model.partition("@")[0]
    flagships = [
        cap for cap in configured if cap.cost_tier == "flagship"
        and (cap.provider, cap.model.partition("@")[0]) != critical_base
    ]
    if current_base != critical_base:
        if not any((cap.provider, cap.model.partition("@")[0]) == current_base for cap in flagships):
            flagship = next((cap for cap in flagships if cap.ready), None)
            if flagship is not None:
                rungs.append((flagship.provider, flagship.model))
        if critical_role is not None:
            critical = _find_capability(configured, critical_role.provider, critical_role.model)
            if critical is not None and critical.ready:
                rungs.append((critical_role.provider, critical_role.model))

    return rungs[attempt - 1] if attempt <= len(rungs) else None


def _higher_efforts(floor: str) -> tuple[str, ...]:
    if not floor or floor not in _EFFORT_ORDER:
        return ()
    return _EFFORT_ORDER[_EFFORT_ORDER.index(floor) + 1:]


def repair_limit(cfg: BatonConfig, task: TaskSpec | None = None) -> int:
    """Validate the project even when the task has its own override."""
    limit = cfg.policies.max_review_rejects
    if cfg.policies.review_limit_coerced or type(limit) is not int or limit < 0:
        raise SchemaValidationError("Project max_review_rejects must be a non-negative integer")
    return task.max_review_rejects if task and task.max_review_rejects is not None else limit


def initial_repair_state(
    cfg: BatonConfig, candidate: rr.Candidate, task: TaskSpec | None = None,
) -> rr.NodeState:
    """Freeze the budget once per cycle. Resume from NodeState, never from live policy."""
    from . import review_repair as rr

    if task and (candidate.node.node_kind != "task" or task.id != candidate.node.target_id):
        raise SchemaValidationError("Repair budget belongs to another node")
    return rr.NodeState(candidate.node, candidate.cycle, repair_limit(cfg, task), candidate)


RepairAvailability = Literal["ready", "busy", "cooldown", "unavailable"]


def _dsh_model_env(command: list[str], target: rr.RepairTarget) -> bool:
    """Only the shipped DSH overlays and those written for local channels consume VIBEBATON_MODEL in place of argv."""
    from . import dsh_profiles, model_catalog

    if not command or PureWindowsPath(command[0]).stem.lower() != "dsh" or target.speed:
        return False
    for flag, path in zip(command, command[1:]):
        if flag != "--patch":
            continue
        path = path.replace("\\", "/")
        if path == "{package_root}/presets/dsh-headless-deepseek.patch.yml":
            efforts = model_catalog._DSH_DEEPSEEK_EFFORTS.get(target.model)
        elif path == "{package_root}/presets/" + model_catalog.DSH_PATCH_FILE:
            efforts = model_catalog._dsh_patch_efforts().get(target.model)
        elif dsh_profiles.is_generated_overlay(path):  # DeepSeek's own channels list no models in theirs
            efforts = (model_catalog.dsh_patch_efforts_for_command(command)
                       or model_catalog._DSH_DEEPSEEK_EFFORTS).get(target.model)
        else:
            continue
        return efforts is not None and (not target.effort or target.effort in efforts)
    return False


def repair_command_ready(provider: ProviderConfig, model: str, workdir: Path, prompt_file: Path,
                         output_file: Path, prompt: str) -> bool:
    from .cli_runner import (dsh_effort_error, format_command_template, resolve_cli_binary,
                             _windows_batch_arg_error)

    if dsh_effort_error(provider, model):
        return False
    try:
        cmd = format_command_template(provider.command, model=model, workdir=workdir,
                                      prompt_file=prompt_file, output_file=output_file, prompt=prompt)
    except ValueError:
        return False
    if not cmd or not cmd[0].strip():
        return False
    cmd[0] = resolve_cli_binary(cmd[0]) or cmd[0]
    return _windows_batch_arg_error(cmd) is None


def _writable_target(cfg: BatonConfig, target: rr.RepairTarget) -> bool:
    from .cli_runner import _opencode_model_slot, dsh_effort_error, format_command_template
    from .diagnosis import validate_node_model

    try:
        spec = validate_node_model(f"{target.provider}:{target.spec}", cfg, needs_worktree_edits=True)
        role, provider = cfg.resolve_role(target.role, {target.role: spec})
        if (not provider or (role.provider, role.model) != (target.provider, target.spec)
                or dsh_effort_error(provider, role.model)):
            return False
        # Match review_template_error's placeholder grammar without its read-only CLI policy.
        fields = {"model", "model_name", "speed", "effort", "prompt", "prompt_file",
                  "output_file", "package_root", "workdir"}
        opencode = _opencode_model_slot(provider.command)
        if opencode:
            fields.add("opencode_model")
        for token in provider.command:
            if token == "{}":
                continue
            if (token.count("{") != token.count("}") or re.search(r"\{\s*[{}]|\{[a-zA-Z_]+\}\}", token)
                    or any(not m[2] or m[1] not in fields
                           for m in re.finditer(r"""\{(?=\s*[^{}\s"'])([^{}]*)(\}?)""", token))):
                return False
        command = format_command_template(
            provider.command, model=role.model, workdir=Path(), prompt_file=Path(), output_file=Path(),
            require_review_target=not _dsh_model_env(provider.command, target),
        )
    except (KeyError, ValueError):
        return False
    if not command or not command[0].strip():
        return False
    for index, token in enumerate(command):
        option, eq, value = token.partition("=")
        if token.startswith(("-s", "-c")) and len(token) > 2:
            option, eq, value = token[:2], "=", token[2:].lstrip("=")
        if not eq and index + 1 < len(command):
            value = command[index + 1]
        if option in ("--sandbox", "-s", "--permission-mode", "--approval-mode", "--mode") or (opencode and option == "--agent"):
            if value.casefold() in ("read-only", "plan"):
                return False
        if option in ("-c", "--config"):
            key, _, mode = value.partition("=")
            if key.strip() == "sandbox_mode" and mode.strip(" \"'") == "read-only":
                return False
    return True


def build_repair_routing(
    cfg: BatonConfig,
    authorization: rr.RepairAuthorization,
    *,
    credentials_path: Path | None,
    provider_states: Mapping[str, RepairAvailability],
    domain: str = "",
    tier: TaskTier = TaskTier.ROUTINE,
    writer: rr.RepairTarget | None = None,
    tried: tuple[rr.RepairTarget, ...] = (),
    confirmed: rr.RepairSnapshot | None = None,
) -> rr.RepairRouting:
    """Rebuild before dispatch and after waits from the run's confirmed seats only.

    The caller supplies effective node/retry/pin choices and live provider state.
    Keep removed targets in the authorization to preserve locks and fallback order,
    but never give them an executable entry. No sync, probes or config writes.
    """
    from . import credentials, model_catalog, panel_ranking, review_repair as rr

    repair_limit(cfg)
    cache = credentials.default_credentials_path(credentials_path).with_name("model_catalog_cache.json")
    routing = rr.RepairRouting(
        authorization, tuple(model_catalog.get_model_catalog(cache_path=cache)["models"]), {},
        domain=domain, ranking=panel_ranking.read_scene_ranking(cache),
        tier=tier, budget_profile=_validate_budget_profile(cfg.policies.budget_profile),
        writer=writer, tried=tried, confirmed=confirmed,
    )
    availability: dict[rr.RepairTarget, RepairAvailability] = {}
    unverifiable: set[rr.RepairTarget] = set()
    reasons: dict[rr.RepairTarget, str] = {}
    for seat in rr._execution_seats(authorization):
        start = seat.target
        status = provider_states.get(start.provider)
        if status is None or status == "unavailable":
            reasons[start] = "provider_removed" if start.provider not in cfg.providers else "provider_unavailable"
            continue
        if not _writable_target(cfg, start):
            reasons[start] = "invalid_command"
            continue
        capability = rr.repair_capability(start, routing)
        entry = model_catalog.find_catalog_model(start.provider, start.model, routing.catalog)
        speeds = (entry or {}).get("provider_speeds", {})
        declared = ((entry or {}).get("effort_sources", {}).get(start.provider) in ("cli_models", "cli_declared")
                    and start.provider in (entry or {}).get("provider_efforts", {}))
        if start.speed and start.provider in speeds and start.speed not in capability.speeds:
            reasons[start] = "unsupported_spec"
            continue
        # A revoked rung is still a comparison origin. Validate each higher
        # target independently, then intersect with the frozen ladder.
        if start.effort and declared and start.effort not in capability.efforts:
            reasons[start] = "unsupported_spec"
        else:
            availability[start] = status
            if not capability.supports(start):
                unverifiable.add(start)
                continue
        for effort in _higher_efforts(start.effort):
            target = replace(start, effort=effort)
            if capability.supports(target) and _writable_target(cfg, target):
                availability[target] = status
    return replace(routing, availability=availability, unverifiable=frozenset(unverifiable),
                   unavailable_reasons=reasons)

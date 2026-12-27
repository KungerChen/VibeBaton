"""Declarative configuration loading with hot-reload and role/provider decoupling."""

from __future__ import annotations

import copy
import importlib
import json
import logging
import math
import os
import re
import threading
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Literal, TypedDict

from vibebaton import RESOURCE_ROOT
from .approval_policy import APPROVAL_PRESETS, derive_preset, normalize_gates
from .model_speed import split_speed
from .schemas import is_panel_member_id

_LOGGER = logging.getLogger(__name__)
ALLOWED_BUDGET_PROFILES = ("eco", "balanced", "max_quality")
_WEBHOOK_FORMATS = ("auto", "generic", "slack", "discord", "feishu", "wecom", "dingtalk")
_DYNAMIC_EFFORTS = ("low", "high", "max")
# Ids the model picker used to emit; `claude --model` rejects them, so saved overrides are mapped to the real ids.
_LEGACY_CLAUDE_MODEL_IDS = {
    "fable-5.2": "claude-fable-5-2",
    "opus-5.5": "claude-opus-5-5",
    "sonnet-5.5": "claude-sonnet-5-5",
    "haiku-5.5": "claude-haiku-5-5",
}
CostTier = Literal["eco", "standard", "flagship"]

# Match whole tokens in the base model name, in table order. Other models are standard.
_MODEL_COST_TIERS: tuple[tuple[CostTier, tuple[str, ...]], ...] = (
    ("eco", ("flash", "haiku", "lite", "mini", "nano", "hydrogen")),
    ("flagship", ("astra", "fable", "flagship", "opus", "pro")),
)


@dataclass
class DaemonSettings:
    db_path: str = ".baton/state.sqlite"
    worktree_root: str = ".baton/worktrees"
    base_branch: str = "main"
    dev_branch: str = "dev"
    prevent_sleep_windows: bool = True
    default_stall_timeout_sec: int = 300
    default_hard_timeout_sec: int = 1800
    poll_interval_sec: float = 1.0


@dataclass
class PolicySettings:
    machine_gate_before_ai_review: bool = True
    max_self_heal_attempts: int = 2
    max_review_rejects: int = 2
    require_human_approval_at: list[str] = field(
        default_factory=lambda: list(APPROVAL_PRESETS["smart_guard"])
    )
    budget_profile: str = "balanced"
    auto_resolve_merge_conflicts: bool = True
    max_conflict_resolve_attempts: int = 1
    gate_timeout_sec: int = 1800
    max_quota_sleep_sec: int = 21600
    # Legacy runs still use the int-coerced value. V1 also checks its original type.
    review_limit_coerced: bool = field(default=False, repr=False)
    subscription_only: bool = False
    review_separation: str = "relaxed"


class ApprovalPolicySummary(TypedDict):
    gates: list[str]
    preset: str


def approval_policy_of(policies: PolicySettings) -> ApprovalPolicySummary:
    """Project the configured gates as an API-ready policy summary."""
    gates = normalize_gates(policies.require_human_approval_at)
    return {"gates": list(gates), "preset": derive_preset(gates)}


@dataclass
class NotificationSettings:
    enabled: bool = True
    desktop_toast: bool = True
    terminal_bell: bool = True
    webhook_url: str = field(default="", repr=False)
    webhook_url_env: str = ""
    webhook_format: str = "auto"
    webhook_timeout_sec: float = 5.0
    on_waiting_human: bool = True
    on_ready_for_final_gate: bool = True
    on_failed: bool = True
    on_paused: bool = True
    on_long_cooldown_sec: int = 300
    quiet_hours_enabled: bool = False
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "08:00"
    quiet_hours_timezone: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.webhook_format, str) or self.webhook_format not in _WEBHOOK_FORMATS:
            allowed = ", ".join(_WEBHOOK_FORMATS)
            raise ValueError(f"Invalid notifications.webhook_format. Expected one of {allowed}.")
        for key in ("quiet_hours_start", "quiet_hours_end"):
            value = getattr(self, key)
            if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                raise ValueError(f"Invalid notifications.{key}. Expected HH:MM.")


@dataclass
class PricingSettings:
    auto_sync: bool = True
    refresh_interval_hours: int = 24
    source_url: str = (
        "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
    )
    timeout_sec: float = 5.0
    cache_path: str = ""  # Defaults to ~/.vibebaton/pricing_cache.json.
    custom_path: str = ""  # Defaults to ~/.vibebaton/custom_pricing.json.
    custom: dict[str, dict[str, float]] = field(default_factory=dict)


@dataclass
class ProviderConfig:
    name: str
    type: str = "cli"
    max_concurrency: int = 1
    cooldown_backoff_sec: list[int] = field(default_factory=lambda: [300, 900, 1800])
    rate_limit_regex: str = r"(rate.?limit|usage.?limit|429|quota|overloaded)"
    command: list[str] = field(default_factory=list)
    prompt_via: str = "stdin"  # "stdin" | "arg" | "file"
    env: dict[str, str] = field(default_factory=dict)
    stall_timeout_sec: int | None = None
    hard_timeout_sec: int | None = None
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"
    headers: dict[str, str] = field(default_factory=dict)
    model_pricing: dict[str, dict[str, float]] = field(default_factory=dict)
    auth_error_regex: str = r"(failed to authenticate|not logged in|oauth\S*\s.{0,40}(expired|invalid)|\b401\b|unauthori[sz]ed)"
    billing_kind: str | None = None


@dataclass
class ModelCapability:
    """A configured model spec and the efforts available for its base model."""

    provider: str
    model: str
    efforts: list[str]
    cost_tier: CostTier
    ready: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FallbackTarget:
    provider: str
    model: str


@dataclass
class RoleConfig:
    name: str
    provider: str
    model: str
    prompt_file: str | None = None
    fallback: list[FallbackTarget] = field(default_factory=list)


@dataclass
class PanelMemberConfig:
    """One read-only specialist consulted during the 00_PANEL phase."""

    id: str
    perspective: str
    provider: str
    model: str
    prompt_file: str = "prompts/panel_specialist.md"
    fallback: list[FallbackTarget] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not is_panel_member_id(self.id):
            raise ValueError(f"Invalid panel member id for report and invocation files: {self.id!r}")


@dataclass
class PanelSettings:
    """Optional [panel] section. Omitted means a disabled panel with no members."""

    enabled: bool = False
    auto_team: bool = True
    max_concurrency: int = 3
    synthesizer_provider: str = "claude_sub"
    synthesizer_model: str = "sonnet@high"
    synthesizer_prompt_file: str = "prompts/panel_synthesizer.md"
    arbitration_rules: list[str] = field(default_factory=list)
    members: list[PanelMemberConfig] = field(default_factory=list)
    # Per-run opt-in and consent supplied by launch preflight.
    cross_review: bool = False
    cross_review_snapshot: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        ids = [member.id.casefold() for member in self.members]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate panel member ids would share a report file")


@dataclass
class LimitSettings:
    max_invocations: int = 0
    max_model_minutes: float = 0.0
    max_reported_cost_usd: float = 0.0

    @property
    def has_any_limit(self) -> bool:
        return self.max_invocations > 0 or self.max_model_minutes > 0 or self.max_reported_cost_usd > 0


@dataclass
class DiagnosisSettings:
    """Optional [diagnosis] section: read-only diagnosis of failed runs."""

    auto_on_failure: bool = True
    auto_apply: bool = False
    model: str | None = None


@dataclass(frozen=True)
class UnattendedSettings:
    enabled: bool = False
    confirm_node_budget: bool = True
    use_recommended_limits: bool = False


@dataclass
class WorktreeSettings:
    """Optional [worktree] section: shared dependency junctions and pre-seeded test configs."""

    shared_dirs: list[str] = field(default_factory=list)
    copy_files: list[str] = field(default_factory=list)
    explicit: bool = False


@dataclass
class BatonConfig:
    daemon: DaemonSettings
    policies: PolicySettings
    providers: dict[str, ProviderConfig]
    roles: dict[str, RoleConfig]
    source_path: Path | None = None
    notifications: NotificationSettings = field(default_factory=NotificationSettings)
    pricing: PricingSettings = field(default_factory=PricingSettings)
    panel: PanelSettings = field(default_factory=PanelSettings)
    limits: LimitSettings = field(default_factory=LimitSettings)
    diagnosis: DiagnosisSettings = field(default_factory=DiagnosisSettings)
    worktree: WorktreeSettings = field(default_factory=WorktreeSettings)
    unattended: UnattendedSettings = field(default_factory=UnattendedSettings)

    def resolve_role_name(self, preferred: str, *fallbacks: str) -> str:
        """Return the first configured role in preference order."""
        candidates = (preferred, *fallbacks)
        for name in candidates:
            if name in self.roles:
                return name
        raise KeyError(f"No configured role matches {candidates}. Available roles: {sorted(self.roles)}")

    def resolve_role(
        self,
        role_name: str,
        model_overrides: dict[str, str] | None = None,
    ) -> tuple[RoleConfig, ProviderConfig | None]:
        """Resolve a logical role to its role config + provider config, applying optional overrides."""
        if role_name not in self.roles:
            raise KeyError(f"Unknown role '{role_name}'. Available roles: {sorted(self.roles)}")
        base_role = self.roles[role_name]
        provider_name = base_role.provider
        model_name = base_role.model

        if model_overrides and role_name in model_overrides:
            override = model_overrides[role_name].strip()
            if ":" in override and override.split(":", 1)[0] in self.providers:
                provider_name, model_name = override.split(":", 1)
            else:
                model_name = override
            if provider_name == "claude_sub":
                base_model, at, effort = model_name.partition("@")
                model_name = _LEGACY_CLAUDE_MODEL_IDS.get(base_model, base_model) + at + effort

        resolved_role = RoleConfig(
            name=base_role.name,
            provider=provider_name,
            model=model_name,
            prompt_file=base_role.prompt_file,
            fallback=list(base_role.fallback),
        )
        if provider_name == "host_native":
            return resolved_role, None
        if provider_name not in self.providers:
            raise KeyError(
                f"Role '{role_name}' references unknown provider '{provider_name}'. "
                f"Available providers: {sorted(self.providers)}"
            )
        return resolved_role, self.providers[provider_name]


def _role_targets(role: RoleConfig) -> Iterator[tuple[str, str]]:
    yield role.provider, role.model
    for target in role.fallback:
        yield target.provider, target.model


def build_model_catalog(
    cfg: BatonConfig, provider_checks: Mapping[str, Mapping[str, Any]] | None = None
) -> list[ModelCapability]:
    """List distinct configured targets in role and fallback order.

    An effort suffix or an effort-aware CLI template enables the CLI ladder.
    Explicit suffixes such as xhigh remain available. With a check mapping,
    providers omitted from the mapping are unverified and marked unready.
    """
    catalog: dict[tuple[str, str], ModelCapability] = {}
    for role in cfg.roles.values():
        for provider, model in _role_targets(role):
            if provider not in cfg.providers or not model.strip() or (provider, model) in catalog:
                continue
            provider_config = cfg.providers[provider]
            base_model, _, effort = split_speed(model)[0].partition("@")
            efforts: list[str] = []
            if provider_config.type == "cli" and (
                effort or any("{effort}" in token for token in provider_config.command)
            ):
                efforts.extend(_DYNAMIC_EFFORTS)
            if effort and effort not in efforts:
                efforts.append(effort)

            words = set(re.findall(r"[a-z0-9]+", base_model.lower()))
            cost_tier = next(
                (tier for tier, markers in _MODEL_COST_TIERS if words.intersection(markers)),
                "standard",
            )
            check = None if provider_checks is None else provider_checks.get(provider, {})
            catalog[provider, model] = ModelCapability(
                provider=provider,
                model=model,
                efforts=efforts,
                cost_tier=cost_tier,
                ready=check is None or check.get("ok") is True,
                detail="" if check is None else check.get("detail", ""),
            )
    return list(catalog.values())


def _validate_budget_profile(value: object) -> str:
    if not isinstance(value, str) or value not in ALLOWED_BUDGET_PROFILES:
        allowed = ", ".join(ALLOWED_BUDGET_PROFILES)
        raise ValueError(f"Invalid policies.budget_profile {value!r}. Expected one of {allowed}.")
    return value


def _load_raw_mapping(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    raw_bytes = path.read_bytes()
    if suffix == ".toml":
        return tomllib.loads(raw_bytes.decode("utf-8"))
    if suffix == ".json":
        data = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Config JSON in {path} must be an object")
        return data
    if suffix in (".yaml", ".yml"):
        try:
            # Optional third-party dependency: loaded dynamically so the package
            # keeps zero static non-stdlib imports.
            yaml = importlib.import_module("yaml")
        except ImportError as exc:
            raise RuntimeError(
                f"Cannot read YAML config '{path}' because PyYAML is not installed. "
                "Use TOML (.toml) / JSON (.json) or install vibebaton[yaml]."
            ) from exc
        data = yaml.safe_load(raw_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Config YAML in {path} must be a mapping")
        return data
    raise ValueError(f"Unsupported config format '{suffix}' for {path}")


def _parse_fallback_targets(items: object) -> list[FallbackTarget]:
    """Keep only well-formed {provider, model} entries, in order."""
    return [
        FallbackTarget(provider=str(fb["provider"]), model=str(fb["model"]))
        for fb in (items or [])
        if isinstance(fb, dict) and "provider" in fb and "model" in fb
    ]


def _parse_panel(raw: object, providers: Mapping[str, ProviderConfig]) -> PanelSettings:
    if raw is None:
        return PanelSettings()
    if not isinstance(raw, Mapping):
        raise ValueError("Invalid panel. Expected a table.")
    members_raw = raw.get("members", [])
    if not isinstance(members_raw, list) or any(not isinstance(m, Mapping) for m in members_raw):
        raise ValueError("Invalid panel.members. Expected an array of tables.")

    members: list[PanelMemberConfig] = []
    for index, item in enumerate(members_raw):
        member_id = str(item.get("id", "")).strip()
        if not member_id:
            raise ValueError(f"Invalid panel.members[{index}].id. Expected a non-empty string.")
        perspective = str(item.get("perspective", "")).strip()
        if not perspective:
            raise ValueError(f"Panel member {member_id!r} needs a non-empty perspective.")
        provider = str(item.get("provider", ""))
        if provider not in providers:
            raise ValueError(
                f"Panel member {member_id!r} references unknown provider {provider!r}. "
                f"Available providers: {sorted(providers)}"
            )
        members.append(PanelMemberConfig(
            id=member_id,
            perspective=perspective,
            provider=provider,
            model=str(item.get("model", "")),
            prompt_file=str(item.get("prompt_file") or PanelMemberConfig.prompt_file),
            fallback=_parse_fallback_targets(item.get("fallback")),
        ))

    return PanelSettings(
        enabled=bool(raw.get("enabled", PanelSettings.enabled)),
        auto_team=bool(raw.get("auto_team", PanelSettings.auto_team)),
        max_concurrency=max(1, int(raw.get("max_concurrency", PanelSettings.max_concurrency))),
        synthesizer_provider=str(raw.get("synthesizer_provider", PanelSettings.synthesizer_provider)),
        synthesizer_model=str(raw.get("synthesizer_model", PanelSettings.synthesizer_model)),
        synthesizer_prompt_file=str(
            raw.get("synthesizer_prompt_file", PanelSettings.synthesizer_prompt_file)
        ),
        arbitration_rules=[str(rule) for rule in raw.get("arbitration_rules", [])],
        members=members,
    )


def _parse_limits(raw: object) -> LimitSettings:
    if raw is None:
        return LimitSettings()
    if not isinstance(raw, Mapping):
        raise ValueError("Invalid limits. Expected a table.")

    allowed_keys = {
        "max_invocations",
        "max_model_minutes",
        "max_reported_cost_usd",
    }
    for key in raw:
        if key not in allowed_keys:
            raise ValueError(
                f"Invalid limits.{key}: unknown limit key. Expected one of "
                "max_invocations, max_model_minutes, max_reported_cost_usd."
            )

    max_invocations = raw.get("max_invocations", 0)
    if type(max_invocations) is not int or max_invocations < 0:
        raise ValueError(
            f"Invalid limits.max_invocations {max_invocations!r}. Expected a whole number >= 0."
        )

    parsed_floats: dict[str, float] = {}
    for key in ("max_model_minutes", "max_reported_cost_usd"):
        value = raw.get(key, 0.0)
        parsed_value: float | None = None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                parsed_value = float(value)
            except (OverflowError, ValueError):
                pass
        if parsed_value is None or not math.isfinite(parsed_value) or parsed_value < 0.0:
            raise ValueError(
                f"Invalid limits.{key} {value!r}. Expected a finite number >= 0."
            )
        parsed_floats[key] = parsed_value

    return LimitSettings(
        max_invocations=max_invocations,
        max_model_minutes=parsed_floats["max_model_minutes"],
        max_reported_cost_usd=parsed_floats["max_reported_cost_usd"],
    )


def _parse_diagnosis(raw: object) -> DiagnosisSettings:
    if raw is None:
        return DiagnosisSettings()
    if not isinstance(raw, Mapping):
        raise ValueError("Invalid diagnosis. Expected a table.")
    parsed: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in ("auto_on_failure", "auto_apply", "model"):
            raise ValueError(
                f"Invalid diagnosis.{key}: unknown key. Expected auto_on_failure, auto_apply, or model."
            )
        if key == "model":
            if value is not None and not isinstance(value, str):
                raise ValueError(f"Invalid diagnosis.model {value!r}. Expected a provider:model string.")
            cleaned = value.strip() if isinstance(value, str) else ""
            parsed[key] = cleaned or None
        else:
            if type(value) is not bool:
                raise ValueError(f"Invalid diagnosis.{key} {value!r}. Expected true or false.")
            parsed[key] = value
    return DiagnosisSettings(**parsed)


def normalize_worktree_relpath(raw: object, *, field_name: str) -> str:
    """Validate and normalize a repository-relative POSIX path for ``[worktree]`` entries."""
    if not isinstance(raw, str):
        raise ValueError(f"Invalid {field_name}: expected a string path.")
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.rstrip("/")
    if not cleaned or cleaned == ".":
        raise ValueError(f"Invalid {field_name} {raw!r}: path cannot be empty.")
    if cleaned.startswith("/") or Path(cleaned).anchor:
        raise ValueError(f"Invalid {field_name} {raw!r}: path must be relative to the repository.")
    parts = cleaned.split("/")
    if ":" in parts[0]:
        raise ValueError(f"Invalid {field_name} {raw!r}: drive paths are not allowed.")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Invalid {field_name} {raw!r}: path traversal and empty segments are not allowed.")
    if parts[0].casefold() in (".git", ".baton"):
        raise ValueError(f"Invalid {field_name} {raw!r}: '.git' and '.baton' entries are forbidden.")
    return "/".join(parts)


def _normalize_worktree_list(raw: object, *, field_name: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"Invalid {field_name}. Expected a list of strings.")
    return list(dict.fromkeys(normalize_worktree_relpath(item, field_name=field_name) for item in raw))


def validate_worktree_paths(shared_dirs: list[str], copy_files: list[str]) -> WorktreeSettings:
    """Normalize and cross-validate ``shared_dirs`` and ``copy_files`` for an explicit ``[worktree]``."""
    dirs = _normalize_worktree_list(shared_dirs, field_name="worktree.shared_dirs")
    files = _normalize_worktree_list(copy_files, field_name="worktree.copy_files")
    for idx, a in enumerate(dirs):
        for b in dirs[idx + 1:]:
            if a.startswith(b + "/") or b.startswith(a + "/"):
                raise ValueError(f"Invalid worktree.shared_dirs: '{a}' overlaps nested path '{b}'.")
    for idx, a in enumerate(files):
        for b in files[idx + 1:]:
            if a.startswith(b + "/") or b.startswith(a + "/"):
                raise ValueError(f"Invalid worktree.copy_files: '{a}' cannot overlap '{b}'.")
    for s in dirs:
        for f in files:
            if f == s or f.startswith(s + "/") or s.startswith(f + "/"):
                raise ValueError(f"Invalid worktree presets: copy_files '{f}' overlaps shared_dirs '{s}'.")
    return WorktreeSettings(shared_dirs=dirs, copy_files=files, explicit=True)


def _parse_worktree(raw: object) -> WorktreeSettings:
    if raw is None:
        return WorktreeSettings()
    if not isinstance(raw, Mapping):
        raise ValueError("Invalid worktree. Expected a table.")
    for key in raw:
        if key not in ("shared_dirs", "copy_files"):
            raise ValueError(
                f"Invalid worktree.{key}: unknown key. Expected shared_dirs or copy_files."
            )
    return validate_worktree_paths(
        _normalize_worktree_list(raw.get("shared_dirs"), field_name="worktree.shared_dirs"),
        _normalize_worktree_list(raw.get("copy_files"), field_name="worktree.copy_files"),
    )


def parse_config_dict(raw: dict[str, Any], source_path: Path | None = None) -> BatonConfig:
    for section in (
        "daemon", "policies", "providers", "roles", "pricing", "notifications", "panel", "limits", "diagnosis",
        "worktree", "unattended",
    ):
        if section in raw and not isinstance(raw[section], dict):
            raise ValueError(f"Invalid {section}. Expected a table.")

    unattended = raw.get("unattended", {})
    for key, value in unattended.items():
        if key not in {f.name for f in fields(UnattendedSettings)}:
            raise ValueError(f"Invalid unattended.{key}: unknown key.")
        if type(value) is not bool:
            raise ValueError(f"Invalid unattended.{key}. Expected true or false.")

    d_raw = raw.get("daemon", {})
    daemon = DaemonSettings(
        db_path=str(d_raw.get("db_path", ".baton/state.sqlite")),
        worktree_root=str(d_raw.get("worktree_root", ".baton/worktrees")),
        base_branch=str(d_raw.get("base_branch", "main")),
        dev_branch=str(d_raw.get("dev_branch", "dev")),
        prevent_sleep_windows=bool(d_raw.get("prevent_sleep_windows", True)),
        default_stall_timeout_sec=int(d_raw.get("default_stall_timeout_sec", 300)),
        default_hard_timeout_sec=int(d_raw.get("default_hard_timeout_sec", 1800)),
        poll_interval_sec=float(d_raw.get("poll_interval_sec", 1.0)),
    )

    p_raw = raw.get("policies", {})
    from .review_separation import POLICY_VALUES

    review_separation = p_raw.get("review_separation", PolicySettings.review_separation)
    if review_separation not in POLICY_VALUES:
        raise ValueError("Invalid policies.review_separation. Expected relaxed, default or strict.")
    subscription_only = p_raw.get("subscription_only", PolicySettings.subscription_only)
    if not isinstance(subscription_only, bool):
        raise ValueError("Invalid policies.subscription_only. Expected true or false.")
    try:
        approval_gates = normalize_gates(
            p_raw.get("require_human_approval_at", list(APPROVAL_PRESETS["smart_guard"]))
        )
    except ValueError as exc:
        raise ValueError(f"Invalid policies.require_human_approval_at. {exc}") from exc
    gate_timeout_sec = int(p_raw.get("gate_timeout_sec", PolicySettings.gate_timeout_sec))
    if gate_timeout_sec <= 0:
        raise ValueError("Invalid policies.gate_timeout_sec. It must be a positive number of seconds.")
    raw_max_quota_sleep = p_raw.get("max_quota_sleep_sec", PolicySettings.max_quota_sleep_sec)
    if type(raw_max_quota_sleep) is not int or raw_max_quota_sleep < 0:
        raise ValueError("Invalid policies.max_quota_sleep_sec. Expected a whole number >= 0.")
    raw_review_limit = p_raw.get("max_review_rejects", PolicySettings.max_review_rejects)
    policies = PolicySettings(
        machine_gate_before_ai_review=bool(p_raw.get("machine_gate_before_ai_review", True)),
        max_self_heal_attempts=int(p_raw.get("max_self_heal_attempts", 2)),
        max_review_rejects=int(raw_review_limit),
        review_limit_coerced=type(raw_review_limit) is not int,
        require_human_approval_at=list(approval_gates),
        budget_profile=_validate_budget_profile(p_raw.get("budget_profile", PolicySettings.budget_profile)),
        auto_resolve_merge_conflicts=bool(
            p_raw.get("auto_resolve_merge_conflicts", PolicySettings.auto_resolve_merge_conflicts)
        ),
        max_conflict_resolve_attempts=int(
            p_raw.get("max_conflict_resolve_attempts", PolicySettings.max_conflict_resolve_attempts)
        ),
        gate_timeout_sec=gate_timeout_sec,
        max_quota_sleep_sec=raw_max_quota_sleep,
        subscription_only=subscription_only,
        review_separation=review_separation,
    )

    n_raw = raw.get("notifications", {})
    notifications = NotificationSettings(
        quiet_hours_enabled=n_raw.get("quiet_hours_enabled", NotificationSettings.quiet_hours_enabled),
        quiet_hours_start=n_raw.get("quiet_hours_start", NotificationSettings.quiet_hours_start),
        quiet_hours_end=n_raw.get("quiet_hours_end", NotificationSettings.quiet_hours_end),
        quiet_hours_timezone=n_raw.get("quiet_hours_timezone", NotificationSettings.quiet_hours_timezone),
        enabled=bool(n_raw.get("enabled", NotificationSettings.enabled)),
        desktop_toast=bool(n_raw.get("desktop_toast", NotificationSettings.desktop_toast)),
        terminal_bell=bool(n_raw.get("terminal_bell", NotificationSettings.terminal_bell)),
        webhook_url=str(n_raw.get("webhook_url", NotificationSettings.webhook_url)),
        webhook_url_env=str(n_raw.get("webhook_url_env", NotificationSettings.webhook_url_env)),
        webhook_format=n_raw.get("webhook_format", NotificationSettings.webhook_format),
        webhook_timeout_sec=float(
            n_raw.get("webhook_timeout_sec", NotificationSettings.webhook_timeout_sec)
        ),
        on_waiting_human=bool(n_raw.get("on_waiting_human", NotificationSettings.on_waiting_human)),
        on_ready_for_final_gate=bool(
            n_raw.get("on_ready_for_final_gate", NotificationSettings.on_ready_for_final_gate)
        ),
        on_failed=bool(n_raw.get("on_failed", NotificationSettings.on_failed)),
        on_paused=bool(n_raw.get("on_paused", NotificationSettings.on_paused)),
        on_long_cooldown_sec=int(
            n_raw.get("on_long_cooldown_sec", NotificationSettings.on_long_cooldown_sec)
        ),
    )

    pricing_raw = raw.get("pricing", {})
    custom_pricing = pricing_raw.get("custom", {})
    if not isinstance(custom_pricing, Mapping) or any(
        not isinstance(rates, Mapping) for rates in custom_pricing.values()
    ):
        raise ValueError("Invalid pricing.custom. Expected a table of model rates.")
    pricing = PricingSettings(
        auto_sync=bool(pricing_raw.get("auto_sync", PricingSettings.auto_sync)),
        refresh_interval_hours=int(
            pricing_raw.get("refresh_interval_hours", PricingSettings.refresh_interval_hours)
        ),
        source_url=str(pricing_raw.get("source_url", PricingSettings.source_url)),
        timeout_sec=float(pricing_raw.get("timeout_sec", PricingSettings.timeout_sec)),
        cache_path=str(pricing_raw.get("cache_path", PricingSettings.cache_path)),
        custom_path=str(pricing_raw.get("custom_path", PricingSettings.custom_path)),
        custom={
            str(model): {str(rate): float(value) for rate, value in rates.items()}
            for model, rates in custom_pricing.items()
        },
    )

    providers_raw = raw.get("providers", {})
    if not isinstance(providers_raw, Mapping):
        raise ValueError("Invalid providers. Expected a table.")
    providers: dict[str, ProviderConfig] = {}
    for name, item in providers_raw.items():
        if not isinstance(item, Mapping):
            raise ValueError(f"Invalid providers.{name}. Expected a table.")
        provider_type = item.get("type", ProviderConfig.type)
        if provider_type not in ("cli", "http", "fixed"):
            raise ValueError(f"Invalid providers.{name}.type. Expected cli, http, or fixed.")
        prompt_via = item.get("prompt_via", ProviderConfig.prompt_via)
        if prompt_via not in ("stdin", "arg", "file"):
            raise ValueError(f"Invalid providers.{name}.prompt_via. Expected stdin, arg, or file.")
        rate_limit_regex = str(item.get("rate_limit_regex", ProviderConfig.rate_limit_regex))
        if rate_limit_regex:
            try:
                re.compile(rate_limit_regex, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"Invalid providers.{name}.rate_limit_regex: {exc}") from exc
        auth_error_regex = str(item.get("auth_error_regex", ProviderConfig.auth_error_regex))
        if auth_error_regex:
            try:
                re.compile(auth_error_regex, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"Invalid providers.{name}.auth_error_regex: {exc}") from exc

        billing_kind = item.get("billing_kind")
        if billing_kind not in (None, "subscription", "metered"):
            raise ValueError(f"Invalid providers.{name}.billing_kind. Expected subscription or metered.")
        providers[name] = ProviderConfig(
            billing_kind=billing_kind,
            name=name,
            type=provider_type,
            max_concurrency=max(1, int(item.get("max_concurrency", 1))),
            cooldown_backoff_sec=[int(s) for s in item.get("cooldown_backoff_sec", [300, 900, 1800])],
            rate_limit_regex=rate_limit_regex,
            command=[str(c) for c in item.get("command", [])],
            prompt_via=prompt_via,
            env={str(k): str(v) for k, v in item.get("env", {}).items()},
            stall_timeout_sec=(
                int(item["stall_timeout_sec"]) if item.get("stall_timeout_sec") is not None else None
            ),
            hard_timeout_sec=(
                int(item["hard_timeout_sec"]) if item.get("hard_timeout_sec") is not None else None
            ),
            base_url=str(item.get("base_url", ProviderConfig.base_url)),
            api_key_env=str(item.get("api_key_env", ProviderConfig.api_key_env)),
            headers={str(k): str(v) for k, v in item.get("headers", {}).items()},
            model_pricing={
                str(model): {str(rate): float(value) for rate, value in rates.items()}
                for model, rates in item.get("model_pricing", {}).items()
            },
            auth_error_regex=auth_error_regex,
        )

    if "opencode_http" not in providers:
        from . import opencode_api

        if opencode_api.resolve_opencode_api_key():
            providers["opencode_http"] = copy.deepcopy(opencode_api.OPENCODE_HTTP_PROVIDER)

    from . import dsh_profiles

    dsh_profiles.merge_discovered_dsh_providers(providers)

    roles_raw = raw.get("roles", {})
    if not isinstance(roles_raw, Mapping):
        raise ValueError("Invalid roles. Expected a table.")
    roles: dict[str, RoleConfig] = {}
    for name, item in roles_raw.items():
        if not isinstance(item, Mapping):
            raise ValueError(f"Invalid roles.{name}. Expected a table.")
        fallbacks = _parse_fallback_targets(item.get("fallback", []))
        roles[name] = RoleConfig(
            name=name,
            provider=str(item["provider"]),
            model=str(item["model"]),
            prompt_file=str(item["prompt_file"]) if item.get("prompt_file") else None,
            fallback=fallbacks,
        )

    return BatonConfig(
        daemon=daemon,
        policies=policies,
        providers=providers,
        roles=roles,
        source_path=source_path,
        notifications=notifications,
        pricing=pricing,
        panel=_parse_panel(raw.get("panel"), providers),
        limits=_parse_limits(raw.get("limits")),
        diagnosis=_parse_diagnosis(raw.get("diagnosis")),
        worktree=_parse_worktree(raw.get("worktree")),
        unattended=UnattendedSettings(**unattended),
    )


def load_config(path: Path) -> BatonConfig:
    """Load and validate a configuration file."""
    return parse_config_dict(_load_raw_mapping(path), source_path=path)


def find_config_path(repo_dir: Path, explicit: Path | None = None) -> Path:
    """Locate configuration file in priority order: explicit > repo local > package example."""
    if explicit is not None:
        return explicit.resolve()
    candidates = [
        repo_dir / ".baton" / "baton.toml",
        repo_dir / "baton.toml",
        repo_dir / ".baton" / "config.json",
        repo_dir / "baton.json",
        repo_dir / ".baton" / "config.yaml",
        RESOURCE_ROOT / "baton.example.toml",
    ]
    for path in candidates:
        if path.exists():
            return path.resolve()
    raise FileNotFoundError(
        f"No VibeBaton config found in {repo_dir}. Run 'baton init' or pass --config."
    )


class HotReloadConfig:
    """Watches config file mtime so users can swap models/policies without restarting the daemon."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self._lock = threading.RLock()
        self._mtime_ns: int = -1
        self._failed_mtime_ns: int | None = None
        self._last_error: str | None = None
        self._config: BatonConfig | None = None
        self.reload(force=True)

    def reload(self, force: bool = False) -> BatonConfig:
        with self._lock:
            if force or self._config is None:
                stat = os.stat(self.path)
                self._config = load_config(self.path)
                self._mtime_ns = stat.st_mtime_ns
                self._failed_mtime_ns = None
                self._last_error = None
                return self._config

            try:
                stat = os.stat(self.path)
            except OSError as exc:
                msg = str(exc)
                if msg != self._last_error:
                    _LOGGER.warning("Failed to stat config %s; keeping previous valid config: %s", self.path, exc)
                    self._last_error = msg
                return self._config

            if stat.st_mtime_ns == self._mtime_ns or stat.st_mtime_ns == self._failed_mtime_ns:
                return self._config

            try:
                self._config = load_config(self.path)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                self._failed_mtime_ns = stat.st_mtime_ns
                self._last_error = str(exc)
                _LOGGER.warning("Failed to hot-reload config %s; keeping previous valid config: %s", self.path, exc)
                return self._config

            self._mtime_ns = stat.st_mtime_ns
            self._failed_mtime_ns = None
            self._last_error = None
            return self._config

    @property
    def current(self) -> BatonConfig:
        return self.reload(force=False)

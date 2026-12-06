"""Approval gate normalization and immutable run policy snapshots."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

ALLOWED_APPROVAL_GATES = (
    "task_scope_amendment",
    "milestone_amendment",
    "milestone_signoff",
    "final_merge",
)
APPROVAL_PRESETS = {
    "step_by_step": ALLOWED_APPROVAL_GATES,
    "smart_guard": ("milestone_amendment", "final_merge"),
    "final_gate_only": ("final_merge",),
}
KNOWN_DISABLED_PRESETS = ("full_auto",)
_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def validate_idempotency_key(key: object) -> str:
    """The one rule for request idempotency keys, shared by /resolve, policy updates and failure retries."""
    if not isinstance(key, str) or not _IDEMPOTENCY_KEY.fullmatch(key):
        raise ValueError("idempotency_key must be 1 to 128 letters, digits or ._:-.")
    return key

_LOGGER = logging.getLogger(__name__)
_FINAL_MERGE_REQUIRED = "final_merge is mandatory this phase."


def _disabled_preset_error(name: str) -> ValueError:
    return ValueError(f"Approval preset {name!r} is disabled. {_FINAL_MERGE_REQUIRED}")


def normalize_gates(raw: object) -> tuple[str, ...]:
    """Validate an approval gate array and return its gates in canonical order."""
    if isinstance(raw, str) and raw in KNOWN_DISABLED_PRESETS:
        raise _disabled_preset_error(raw)
    if not isinstance(raw, list) or any(not isinstance(gate, str) for gate in raw):
        raise ValueError("Approval gates must be a list of strings.")

    gates = set(raw)
    if "rfc_signoff" in gates:
        _LOGGER.warning("Approval gate 'rfc_signoff' is deprecated and has been ignored.")
        gates.remove("rfc_signoff")
    if "plan_amendment" in gates:
        gates.remove("plan_amendment")
        gates.update(("task_scope_amendment", "milestone_amendment"))

    unknown = gates.difference(ALLOWED_APPROVAL_GATES)
    if unknown:
        raise ValueError(f"Unknown approval gates {sorted(unknown)!r}.")
    if "final_merge" not in gates:
        raise ValueError(_FINAL_MERGE_REQUIRED)
    return tuple(gate for gate in ALLOWED_APPROVAL_GATES if gate in gates)


def resolve_preset_name(name: str) -> tuple[str, ...]:
    """Resolve the exact name of an enabled approval preset."""
    if name in KNOWN_DISABLED_PRESETS:
        raise _disabled_preset_error(name)
    if not isinstance(name, str) or name not in APPROVAL_PRESETS:
        raise ValueError(f"Unknown approval preset {name!r}.")
    return APPROVAL_PRESETS[name]


def derive_preset(gates: Iterable[str]) -> str:
    """Return the preset matching the gate set, or custom."""
    selected = set(gates)
    for name, preset_gates in APPROVAL_PRESETS.items():
        if selected == set(preset_gates):
            return name
    return "custom"


@dataclass(frozen=True)
class ApprovalPolicy:
    gates: tuple[str, ...]
    preset: str
    version: int
    scope: str
    source: str

    def to_dict(self) -> dict[str, object]:
        return {
            "gates": list(self.gates),
            "preset": self.preset,
            "version": self.version,
            "scope": self.scope,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ApprovalPolicy:
        """Read an event payload, deriving its preset from the recorded gates."""
        if not isinstance(data, Mapping):
            raise ValueError("Approval policy must be an object.")
        gates = normalize_gates(data.get("gates"))
        version = data.get("version")
        scope, source = data.get("scope"), data.get("source")
        if type(version) is not int or version < 1:
            raise ValueError("Approval policy version must be a positive integer.")
        if not isinstance(scope, str) or not isinstance(source, str):
            raise ValueError("Approval policy scope and source must be strings.")
        return cls(gates=gates, preset=derive_preset(gates), version=version, scope=scope, source=source)


def resolve_launch_policy(
    mode: str,
    explicit: str | list[str] | None,
    project_gates: Sequence[str],
) -> ApprovalPolicy:
    """Resolve the initial run baseline using launch precedence."""
    if explicit is not None:
        gates = resolve_preset_name(explicit) if isinstance(explicit, str) else normalize_gates(explicit)
        source = "explicit"
    elif mode == "interactive":
        gates = APPROVAL_PRESETS["step_by_step"]
        source = "legacy_interactive"
    else:
        gates = normalize_gates(list(project_gates))
        source = "project_default"
    return ApprovalPolicy(gates=gates, preset=derive_preset(gates), version=1, scope="run_baseline", source=source)

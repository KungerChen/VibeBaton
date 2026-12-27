"""Canonical human-intervention counter derived from run event logs."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any, TypedDict, cast

__all__ = [
    "INTERVENTION_CATEGORIES",
    "HumanInterventionsSummary",
    "InterventionCategoryCounts",
    "count_human_interventions",
]

INTERVENTION_CATEGORIES: tuple[str, ...] = (
    "decision",
    "failure_action",
    "run_control",
    "outcome",
    "policy",
    "scope_extension",
)

_HUMAN_ACTORS = frozenset({"human", "operator"})
_AUTO_SOURCES = frozenset({"policy", "policy_apply", "auto_apply"})
_RUN_CONTROL_KINDS = frozenset(
    {
        "run_paused",
        "run_resumed",
        "manual_escalation",
        "run_stopped_for_replan",
    }
)
_OUTCOME_KINDS = frozenset(
    {
        "revision_requested",
        "final_gate_rolled_back",
        "lineage_rolled_back",
    }
)
_SIGNOFF_KINDS = frozenset({"final_gate_approved", "run_completed"})


class InterventionCategoryCounts(TypedDict):
    """Per-category counts of human interventions."""

    decision: int
    failure_action: int
    run_control: int
    outcome: int
    policy: int
    scope_extension: int


class HumanInterventionsSummary(TypedDict):
    """Summary returned by ``count_human_interventions``."""

    total: int
    by_category: InterventionCategoryCounts
    required_signoffs: int


def _extract_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    """Return the parsed event payload, preferring ``payload`` over ``payload_json``."""
    raw_payload = event.get("payload")
    if isinstance(raw_payload, Mapping):
        return dict(raw_payload)
    raw_json = event.get("payload_json")
    if isinstance(raw_json, Mapping):
        return dict(raw_json)
    if not raw_json or not isinstance(raw_json, str):
        return {}
    try:
        loaded = json.loads(raw_json)
    except (TypeError, ValueError, RecursionError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _is_human_event(event: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
    """Return True when the event came from a non-automated human/operator channel."""
    return (
        event.get("actor") in _HUMAN_ACTORS
        and payload.get("source") not in _AUTO_SOURCES
    )


def _applied_scope_extension_id(payload: Mapping[str, Any]) -> int | None:
    """Extract ``payload.applied.scope_extension_event_id`` when present as an int."""
    applied = payload.get("applied")
    if not isinstance(applied, Mapping):
        return None
    scope_event_id = applied.get("scope_extension_event_id")
    if isinstance(scope_event_id, int) and not isinstance(scope_event_id, bool):
        return scope_event_id
    return None


def _classify_human_event(kind: Any, payload: Mapping[str, Any]) -> str | None:
    """Map an unabsorbed human event to one of the six intervention categories."""
    if kind == "human_decision":
        return "decision"
    if kind == "failure_retried":
        return "failure_action"
    if kind in _RUN_CONTROL_KINDS:
        return "run_control"
    if kind in _OUTCOME_KINDS:
        return "outcome"
    if kind == "approval_policy_updated":
        version = payload.get("version")
        if (
            payload.get("scope") == "run_baseline"
            and isinstance(version, (int, float))
            and not isinstance(version, bool)
            and version > 1
        ):
            return "policy"
        return None
    if kind == "task_scope_extended":
        return "scope_extension"
    return None


def count_human_interventions(
    events: Iterable[Mapping[str, Any]],
    *,
    since_event_id: int | None = None,
) -> HumanInterventionsSummary:
    """Count human interventions across sorted run events.

    Pairing runs across the full event sequence sorted by ``event["id"]``:
    Rule 2 (``failure_retried`` absorbing ``applied.scope_extension_event_id``
    and an immediately following human ``run_resumed``) runs before Rule 1
    (unclaimed human ``task_scope_extended`` followed immediately by human
    ``human_decision``). When ``since_event_id`` is given, only primary events
    with ``id > since_event_id`` are counted.
    """
    human_candidates = [event for event in events if event.get("actor") in _HUMAN_ACTORS]
    human_candidates.sort(key=lambda event: event["id"])
    human_entries: list[tuple[Mapping[str, Any], dict[str, Any]]] = []
    for event in human_candidates:
        payload = _extract_payload(event)
        if _is_human_event(event, payload):
            human_entries.append((event, payload))

    # Rule 2 must run before Rule 1 so retry-owned scope extensions are never
    # paired into a subsequent human_decision.
    absorbed_by_retry: set[int] = set()
    absorbed_ids: set[int] = set()
    for index, (event, payload) in enumerate(human_entries):
        if event.get("kind") != "failure_retried":
            continue
        scope_event_id = _applied_scope_extension_id(payload)
        if scope_event_id is not None:
            absorbed_by_retry.add(scope_event_id)
            absorbed_ids.add(scope_event_id)
        if (
            index + 1 < len(human_entries)
            and human_entries[index + 1][0].get("kind") == "run_resumed"
        ):
            absorbed_ids.add(human_entries[index + 1][0]["id"])

    # Rule 1: an unclaimed scope extension immediately preceding a human_decision
    # in the human-event sequence is merged into that decision.
    for index, (event, _payload) in enumerate(human_entries):
        if event.get("kind") != "task_scope_extended":
            continue
        event_id = event["id"]
        if event_id in absorbed_by_retry:
            continue
        if (
            index + 1 < len(human_entries)
            and human_entries[index + 1][0].get("kind") == "human_decision"
        ):
            absorbed_ids.add(event_id)

    counts: dict[str, int] = {category: 0 for category in INTERVENTION_CATEGORIES}
    required_signoffs = 0
    for event, payload in human_entries:
        event_id = event["id"]
        if since_event_id is not None and event_id <= since_event_id:
            continue
        if event_id in absorbed_ids:
            continue
        kind = event.get("kind")
        if kind in _SIGNOFF_KINDS:
            required_signoffs += 1
            continue
        category = _classify_human_event(kind, payload)
        if category is not None:
            counts[category] += 1

    by_category = cast(InterventionCategoryCounts, counts)
    return {
        "total": sum(counts.values()),
        "by_category": by_category,
        "required_signoffs": required_signoffs,
    }

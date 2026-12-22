"""推荐阵容的职责分离预检：2 审 1 执、单模型、lean 小项目三类就绪矩阵。"""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

from tests.test_workflow_recommend import example_config, example_scan
from vibebaton import model_catalog, review_separation as rs
from vibebaton.config import RoleConfig
from vibebaton.workflow_recommend import (
    DetailedWorkflowRecommendation,
    ProviderReadiness,
    ReadinessSnapshot,
    WorkflowLineup,
    build_readiness_snapshot,
    recommend_workflow,
)

ALL_READY = ("agy", "gemini", "claude", "codex", "dsh")
OPUS = "claude-opus-5-5"
NEON = "gemini-4-neon"
EXPECTED_RECOMMENDATION_KEYS = {
    "mode", "preset", "lineup", "size", "reason_code", "explanation_key", "fallback",
    "size_changed", "explanation_codes", "substitutions", "missing_panelists", "effort_changes",
    "panelists", "panel_blocked", "panel_ranking_as_of", "panel_synthesizer",
}


def separation_config():
    cfg = example_config()
    roles = dict(cfg.roles)
    roles["milestone_reviewer"] = RoleConfig("milestone_reviewer", "claude_sub", "opus@high")
    return replace(cfg, roles=roles)


def ready_snapshot(ready=ALL_READY) -> ReadinessSnapshot:
    return build_readiness_snapshot(
        Path("."), separation_config(),
        scan_result=example_scan(ready, http_key=True, keys=("OPENCODE_API_KEY",)),
    )


def role_parts(lineup: WorkflowLineup, role: str,
               snapshot: ReadinessSnapshot | None = None) -> tuple[str, str] | None:
    provider = lineup.get("roles", {}).get(role)
    if not isinstance(provider, str):
        return None
    overrides = lineup.get("model_overrides", {})
    spec = overrides.get(role) if isinstance(overrides, dict) else None
    if not isinstance(spec, str) and snapshot is not None:
        spec = next((
            candidate for item_role, item_provider, candidate in snapshot.implicit_model_specs
            if item_role == role and item_provider == provider
        ), None)
    if not isinstance(spec, str):
        return None
    spec_provider, model, effort = model_catalog.split_spec(spec, provider)
    if spec_provider != provider or not model.strip():
        return None
    return provider, f"{model}@{effort}" if effort else model


def lineup_activation(snapshot: ReadinessSnapshot, lineup: WorkflowLineup):
    models = snapshot.catalog or model_catalog.BUNDLED_MODELS
    candidates = {
        role: [parts] for role in lineup.get("roles", {})
        if (parts := role_parts(lineup, role, snapshot)) is not None
    }
    ready = {p.provider_id for p in snapshot.providers if p.provider_ready and p.credential_ready}
    providers_cfg = {p.provider_id: {"ready": p.provider_id in ready} for p in snapshot.providers}
    activation = rs.compute_activation(
        candidates, models=models, providers_cfg=providers_cfg, subscription_only=False,
    )
    return activation, models


def milestone_conflicts(snapshot: ReadinessSnapshot, lineup: WorkflowLineup, policy: str):
    activation, models = lineup_activation(snapshot, lineup)
    parts = role_parts(lineup, "milestone_reviewer", snapshot)
    if parts is None or not activation.active or not activation.exec_models:
        return []
    reviewer = rs.identity_key(*parts, models=models)
    assignment = rs.Assignment("milestone", "milestone", "M", reviewer, "milestone_reviewer")
    conflicts = []
    for writer in sorted(activation.exec_models):
        ledger = rs.WriterLedger([rs.WriterRecord("milestone", "M", writer, "execute", True)])
        conflicts.extend(rs.find_unsatisfiable(policy, activation, ledger, [assignment]))
    return conflicts


def separation_notes(result: DetailedWorkflowRecommendation) -> list[str]:
    return [code for code in result.explanation_codes if code.startswith("review_separation")]


def two_model_catalog():
    return tuple(
        entry for entry in model_catalog.ensure_resolved(list(model_catalog.BUNDLED_MODELS))
        if entry["id"] in (OPUS, NEON)
    )


def synthetic_snapshot(*, with_bulk_writer: bool, safe_default: bool = False):
    catalog = two_model_catalog()
    opus = model_catalog.normalize_spec("agy_sub", OPUS, "medium", catalog)["spec"]
    neon = model_catalog.normalize_spec("agy_sub", NEON, "medium", catalog)["spec"]
    roles = {
        "milestone_reviewer": "agy_sub",
        "micro_orchestrator": "agy_sub",
        "critical_executor": "agy_sub",
    }
    conflicting = {
        "roles": roles,
        "model_overrides": {
            "milestone_reviewer": opus,
            "micro_orchestrator": neon,
            "critical_executor": opus,
        },
    }
    if with_bulk_writer:
        conflicting["roles"]["bulk_worker"] = "agy_sub"
        conflicting["model_overrides"]["bulk_worker"] = neon
    else:
        conflicting["model_overrides"]["critical_executor"] = opus
    if safe_default:
        # The lean eco_lineup conflicts while the default lineups pass.
        conflicting["model_overrides"] = {
            "milestone_reviewer": neon,
            "micro_orchestrator": opus,
            "critical_executor": neon,
        }
        if with_bulk_writer:
            conflicting["model_overrides"]["bulk_worker"] = opus
    default = conflicting if not safe_default else {
        "roles": dict(conflicting["roles"]),
        "model_overrides": {
            "milestone_reviewer": opus,
            "micro_orchestrator": neon,
            "critical_executor": neon,
            **({"bulk_worker": neon} if with_bulk_writer else {}),
        },
    }
    snapshot = ReadinessSnapshot(
        providers=(ProviderReadiness("agy_sub", "cli", True, True),),
        default_lineup=deepcopy(default),
        eco_lineup=deepcopy(conflicting) if safe_default else deepcopy(default),
        required_roles=tuple(conflicting["roles"]),
        catalog=catalog,
    )
    return snapshot, default, conflicting, opus, neon


class ReviewSeparationRecommendationTests(unittest.TestCase):
    def assert_safe_or_explained(self, snapshot: ReadinessSnapshot,
                                 result: DetailedWorkflowRecommendation) -> None:
        for policy in ("default", "strict"):
            with self.subTest(policy=policy):
                self.assertEqual(milestone_conflicts(snapshot, result.lineup, policy), [])
        self.assertEqual(separation_notes(result), [])

    def test_two_review_one_exec_matrix(self) -> None:
        snapshot = ready_snapshot()
        result = recommend_workflow("medium", snapshot)
        activation, _ = lineup_activation(snapshot, result.lineup)
        self.assertTrue(activation.active)
        self.assertEqual(len(activation.review_models), 2)
        self.assertEqual(len(activation.exec_models), 1)
        self.assertEqual(result.reason_code, "medium_relay")
        self.assert_safe_or_explained(snapshot, result)

    def test_automatic_lineup_replaces_conflicting_milestone_reviewer(self) -> None:
        snapshot = ready_snapshot()
        previous = deepcopy(snapshot.default_lineup)
        previous["roles"]["milestone_reviewer"] = "dsh_opencode"
        previous["model_overrides"]["milestone_reviewer"] = "dsh_opencode:deepseek-v4.1-flash@max"
        original = role_parts(previous, "milestone_reviewer", snapshot)
        self.assertIsNotNone(original)
        previous_key = rs.identity_key(*original, models=snapshot.catalog)
        result = recommend_workflow("medium", snapshot, previous_lineup=previous)
        self.assertEqual(result.reason_code, "medium_relay")
        activation, models = lineup_activation(snapshot, result.lineup)
        reviewer = role_parts(result.lineup, "milestone_reviewer", snapshot)
        self.assertIsNotNone(reviewer)
        reviewer_key = rs.identity_key(*reviewer, models=models)
        self.assertNotEqual(reviewer_key, previous_key)
        self.assertNotIn(reviewer_key, activation.exec_models)
        self.assert_safe_or_explained(snapshot, result)

    def test_customized_conflicting_lineup_is_preserved_and_explained(self) -> None:
        snapshot = ready_snapshot()
        for size in ("small", "medium"):
            with self.subTest(size=size):
                previous = deepcopy(snapshot.default_lineup)
                previous["customized"] = True
                previous["roles"]["milestone_reviewer"] = "dsh_opencode"
                previous["model_overrides"]["milestone_reviewer"] = "dsh_opencode:deepseek-v4.1-flash@max"
                result = recommend_workflow(size, snapshot, previous_lineup=previous)
                self.assertEqual(result.reason_code, "custom_lineup_kept")
                self.assertEqual(result.lineup, previous)
                self.assertTrue(result.lineup["customized"])
                notes = separation_notes(result)
                self.assertEqual(len(notes), 1)
                self.assertTrue(notes[0].isascii())
                self.assertTrue(result.fallback)
                self.assertTrue(milestone_conflicts(snapshot, result.lineup, "default"))
                self.assertTrue(milestone_conflicts(snapshot, result.lineup, "strict"))

    def test_implicit_executor_identity_participates_in_preflight(self) -> None:
        snapshot, default, _, opus, neon = synthetic_snapshot(with_bulk_writer=False)
        default["model_overrides"].pop("critical_executor")
        implicit = replace(
            snapshot,
            default_lineup=deepcopy(default),
            eco_lineup=deepcopy(default),
            implicit_model_targets=(("critical_executor", "agy_sub"),),
            implicit_model_specs=(("critical_executor", "agy_sub", opus),),
        )
        result = recommend_workflow("medium", implicit)
        reviewer = role_parts(result.lineup, "milestone_reviewer", implicit)
        self.assertIsNotNone(reviewer)
        self.assertEqual(rs.identity_key(*reviewer, models=implicit.catalog), NEON)
        self.assert_safe_or_explained(implicit, result)

    def test_conflict_free_implicit_executor_is_not_replaced(self) -> None:
        snapshot, default, _, opus, neon = synthetic_snapshot(with_bulk_writer=False)
        default["model_overrides"].pop("critical_executor")
        default["model_overrides"]["milestone_reviewer"] = neon
        default["model_overrides"]["micro_orchestrator"] = opus
        implicit = replace(
            snapshot,
            default_lineup=deepcopy(default),
            eco_lineup=deepcopy(default),
            implicit_model_targets=(("critical_executor", "agy_sub"),),
            implicit_model_specs=(("critical_executor", "agy_sub", opus),),
        )
        result = recommend_workflow("medium", implicit)
        self.assertEqual(result.lineup["roles"], default["roles"])
        self.assertEqual(result.lineup["model_overrides"], default["model_overrides"])
        self.assert_safe_or_explained(implicit, result)

    def test_implicit_reviewer_identity_participates_in_preflight(self) -> None:
        snapshot, default, _, opus, neon = synthetic_snapshot(with_bulk_writer=False)
        default["model_overrides"].pop("milestone_reviewer")
        implicit = replace(
            snapshot,
            default_lineup=deepcopy(default),
            eco_lineup=deepcopy(default),
            implicit_model_targets=(("milestone_reviewer", "agy_sub"),),
            implicit_model_specs=(("milestone_reviewer", "agy_sub", opus),),
        )
        result = recommend_workflow("medium", implicit)
        reviewer = role_parts(result.lineup, "milestone_reviewer", implicit)
        self.assertIsNotNone(reviewer)
        self.assertEqual(rs.identity_key(*reviewer, models=implicit.catalog), NEON)
        self.assert_safe_or_explained(implicit, result)

    def test_conflict_free_implicit_reviewer_is_not_replaced(self) -> None:
        snapshot, default, _, opus, neon = synthetic_snapshot(with_bulk_writer=False)
        default["model_overrides"].pop("milestone_reviewer")
        default["model_overrides"]["micro_orchestrator"] = opus
        implicit = replace(
            snapshot,
            default_lineup=deepcopy(default),
            eco_lineup=deepcopy(default),
            implicit_model_targets=(("milestone_reviewer", "agy_sub"),),
            implicit_model_specs=(("milestone_reviewer", "agy_sub", neon),),
        )
        result = recommend_workflow("medium", implicit)
        self.assertEqual(result.lineup["roles"], default["roles"])
        self.assertEqual(result.lineup["model_overrides"], default["model_overrides"])
        self.assert_safe_or_explained(implicit, result)

    def test_unknown_implicit_identity_adds_ascii_incomplete_note(self) -> None:
        for role in ("critical_executor", "milestone_reviewer"):
            with self.subTest(role=role):
                snapshot, default, _, opus, _ = synthetic_snapshot(with_bulk_writer=False)
                default["model_overrides"].pop(role)
                unresolved = replace(
                    snapshot,
                    default_lineup=deepcopy(default),
                    eco_lineup=deepcopy(default),
                    implicit_model_targets=((role, "agy_sub"),),
                )
                result = recommend_workflow("medium", unresolved)
                self.assertEqual(result.lineup["roles"], default["roles"])
                self.assertEqual(result.lineup["model_overrides"], default["model_overrides"])
                notes = separation_notes(result)
                self.assertEqual(len(notes), 1)
                self.assertTrue(notes[0].isascii())
                self.assertTrue(result.fallback)

    def test_implicit_targets_from_config_are_resolved(self) -> None:
        snapshot = ready_snapshot()
        specs = {(role, provider): spec for role, provider, spec in snapshot.implicit_model_specs}
        self.assertEqual(specs[("bulk_worker", "dsh_opencode")],
                         "dsh_opencode:deepseek-v4.1-flash@max")
        previous = deepcopy(snapshot.default_lineup)
        previous["roles"]["milestone_reviewer"] = "dsh_opencode"
        previous["model_overrides"]["milestone_reviewer"] = "dsh_opencode:deepseek-v4.1-flash@max"
        previous["model_overrides"].pop("bulk_worker")
        original = role_parts(previous, "milestone_reviewer", snapshot)
        self.assertIsNotNone(original)
        previous_key = rs.identity_key(*original, models=snapshot.catalog)
        result = recommend_workflow("medium", snapshot, previous_lineup=previous)
        self.assertEqual(result.reason_code, "medium_relay")
        reviewer = role_parts(result.lineup, "milestone_reviewer", snapshot)
        self.assertIsNotNone(reviewer)
        self.assertNotEqual(rs.identity_key(*reviewer, models=snapshot.catalog), previous_key)
        self.assert_safe_or_explained(snapshot, result)

    def test_single_model_matrix_is_dormant(self) -> None:
        catalog = tuple(
            entry for entry in model_catalog.ensure_resolved(list(model_catalog.BUNDLED_MODELS))
            if entry["id"] == OPUS
        )
        opus = model_catalog.normalize_spec("agy_sub", OPUS, "medium", catalog)["spec"]
        roles = {
            "milestone_reviewer": "agy_sub",
            "micro_orchestrator": "agy_sub",
            "bulk_worker": "agy_sub",
        }
        lineup = {
            "roles": roles,
            "model_overrides": {role: opus for role in roles},
        }
        snapshot = ReadinessSnapshot(
            providers=(ProviderReadiness("agy_sub", "cli", True, True),),
            default_lineup=deepcopy(lineup),
            eco_lineup=deepcopy(lineup),
            required_roles=tuple(roles),
            catalog=catalog,
        )
        for size in ("small", "medium"):
            with self.subTest(size=size):
                result = recommend_workflow(size, snapshot)
                activation, _ = lineup_activation(snapshot, result.lineup)
                self.assertFalse(activation.active)
                self.assertEqual(activation.review_models, {OPUS})
                self.assertEqual(activation.exec_models, {OPUS})
                self.assert_safe_or_explained(snapshot, result)

    def test_lean_small_project_matrix(self) -> None:
        snapshot = ready_snapshot()
        result = recommend_workflow("small", snapshot)
        self.assertEqual((result.reason_code, result.size), ("small_eco", "small"))
        self.assertEqual(result.lineup["size"], "small")
        self.assertEqual(result.lineup["roles"]["milestone_reviewer"], "claude_sub")
        self.assert_safe_or_explained(snapshot, result)

    def test_lean_branch_replaces_conflicting_eco_reviewer_only_for_small(self) -> None:
        snapshot, _, lean, opus, neon = synthetic_snapshot(with_bulk_writer=False, safe_default=True)
        medium = recommend_workflow("medium", snapshot)
        self.assertEqual(medium.reason_code, "medium_relay")
        medium_reviewer = role_parts(medium.lineup, "milestone_reviewer")
        self.assertEqual(rs.identity_key(*medium_reviewer, models=snapshot.catalog), OPUS)
        self.assertEqual(separation_notes(medium), [])

        small = recommend_workflow("small", snapshot)
        self.assertEqual(small.reason_code, "small_eco")
        small_reviewer = role_parts(small.lineup, "milestone_reviewer")
        self.assertEqual(rs.identity_key(*small_reviewer, models=snapshot.catalog), OPUS)
        self.assertNotEqual(small.lineup, lean)
        self.assertEqual(lean["model_overrides"]["milestone_reviewer"], neon)
        self.assert_safe_or_explained(snapshot, small)

    def test_no_replacement_keeps_lineup_and_adds_ascii_note(self) -> None:
        snapshot, _, _, opus, _ = synthetic_snapshot(with_bulk_writer=True)
        for size in ("medium", "small"):
            with self.subTest(size=size):
                result = recommend_workflow(size, snapshot)
                self.assertEqual(result.lineup["model_overrides"]["milestone_reviewer"], opus)
                notes = separation_notes(result)
                self.assertEqual(len(notes), 1)
                self.assertTrue(notes[0].isascii())
                self.assertTrue(result.fallback)
                self.assertTrue(milestone_conflicts(snapshot, result.lineup, "default"))
                self.assertTrue(milestone_conflicts(snapshot, result.lineup, "strict"))

    def test_existing_recommendation_structure_is_unchanged(self) -> None:
        cfg = example_config()
        snapshot = build_readiness_snapshot(
            Path("."), cfg,
            scan_result=example_scan(ALL_READY, http_key=True, keys=("OPENCODE_API_KEY",)),
        )
        for size in ("small", "medium", "large"):
            with self.subTest(size=size):
                result = recommend_workflow(size, snapshot)
                data = asdict(result)
                self.assertIsInstance(result, DetailedWorkflowRecommendation)
                self.assertEqual(set(data), EXPECTED_RECOMMENDATION_KEYS)
                self.assertIsInstance(data["lineup"], dict)
                self.assertIsInstance(data["explanation_codes"], tuple)
                self.assertIsNone(data["preset"])
                self.assertTrue(all(isinstance(code, str) and code.isascii()
                                    for code in data["explanation_codes"]))
                json.dumps(data)


if __name__ == "__main__":
    unittest.main()

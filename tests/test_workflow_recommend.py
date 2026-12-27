"""Golden examples for deterministic recommendations and panel preflight.

Implementation record 20261126-084728-m2-t3-workflow-recommendation
2026-11-26 08:47 America/Los_Angeles. Scope: the two M2-T3 whitelisted files.
Added the pure recommendation, local readiness snapshot and launch preflight;
panel member fallbacks are not counted as ready primaries because the existing
engine only walks them for specific failures. Unknown previous sizes remain
unknown. Required suite: 61 tests passed; guided-session and CLI-registry suite:
56 tests passed. Panel end-to-end tests emitted subprocess ResourceWarnings but
passed. The new preflight is not yet wired to the launch endpoint or checked
against a live provider; integration must call it before creating a run. Status:
self-tested, awaiting user acceptance. Branch baton/e33e97/m2-t3; baseline
bfd0fb16d82d8c906c01ddd8f60867a68665b357. No commit was created; that revision
is the recovery reference, and the new test file is untracked. The whitelist
excludes the project log and index, so this record is retained here.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock, patch

from vibebaton import cli_registry, model_catalog, workflow_recommend
from vibebaton.config import parse_config_dict
from vibebaton.panel import build_default_panel_settings
from vibebaton.workflow_recommend import (
    LaunchSelectionError,
    ProviderReadiness,
    ReadinessSnapshot,
    build_readiness_snapshot,
    chosen_role_specs,
    plan_flow,
    recommend_workflow,
    rescan_auth_decision,
    validate_launch_selection,
)


def example_config():
    """A complete ready-host example using unchanged baton.toml provider IDs."""
    return parse_config_dict({
        "providers": {
            "agy_sub": {"command": ["agy"]},
            "gemini_sub": {"command": ["gemini"]},
            "claude_sub": {"command": ["claude"]},
            "codex_sub": {"command": ["codex"]},
            "dsh_opencode": {"command": ["dsh"]},
            "gemini_http": {"type": "http", "base_url": "https://example.test/v1", "api_key_env": "GEMINI_API_KEY"},
        },
        "roles": {
            "brainstorm_and_final_gate": {"provider": "agy_sub", "model": "gemini-4-carbon@medium"},
            "tactical_planner": {
                "provider": "claude_sub", "model": "opus@high",
                "fallback": [{"provider": "codex_sub", "model": "gpt-6.2-sol@max"}],
            },
            "micro_orchestrator": {"provider": "codex_sub", "model": "gpt-6.2-sol@high"},
            "bulk_worker": {"provider": "dsh_opencode", "model": "deepseek-v4.1-flash@max"},
            "visual": {"provider": "gemini_http", "model": "gemini-4-neon-high"},
            "research": {"provider": "gemini_sub", "model": "gemini-2.5-pro"},
        },
        "panel": {
            "enabled": True,
            "synthesizer_provider": "gemini_http",
            "synthesizer_model": "gemini-4-neon-high",
            "members": [
                {"id": "ux", "perspective": "UX", "provider": "claude_sub", "model": "opus@high"},
                {"id": "code", "perspective": "Code", "provider": "codex_sub", "model": "gpt-6.2-sol@max"},
            ],
        },
    })


def example_scan(ready: tuple[str, ...], *, http_key: bool = False, keys: tuple[str, ...] = ()):
    entries = []
    for driver in cli_registry.load_cli_registry()["drivers"]:
        status = "ready" if driver["id"] in ready else "missing"
        entries.append({
            "id": driver["id"], "status": status,
            "binary_path": f"C:/fake/{driver['binary']}.cmd" if status == "ready" else None,
            "version": "1" if status == "ready" else None,
            "prereq_missing": [], "reason_en": "", "reason_zh": "",
        })
    present = ["GEMINI_API_KEY"] if http_key else []
    return {"drivers": entries, "http_api_keys_present": [*present, *keys], "scanned_at": 123.0}


def rejection_codes(mode: str, snapshot: ReadinessSnapshot, **options) -> tuple[str, ...]:
    with unittest.TestCase().assertRaises(LaunchSelectionError) as caught:
        validate_launch_selection(mode, snapshot, **options)
    return caught.exception.codes


class WorkflowRecommendationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = example_config()
        self.scan = example_scan(("agy", "gemini", "claude", "codex", "dsh"), http_key=True,
                                 keys=("OPENCODE_API_KEY",))
        self.snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=self.scan)

    def test_golden_example_selects_size_policy_and_real_eco_model(self) -> None:
        # 20261126 workflow tiers: small is a lean tiered team (not one eco model for every role),
        # and preset is always None because presets never changed a Guided run.
        small = recommend_workflow("small", self.snapshot)
        self.assertEqual((small.size, small.mode, small.preset, small.reason_code),
                         ("small", "overnight", None, "small_eco"))
        self.assertFalse(small.fallback)
        # 20261127: a small team is two models, planning/review on the L1 pick and every execution role on
        # the standard-tier pick (no Codex list here, so Sol is capped to the verified high).
        self.assertEqual(small.lineup["model_overrides"]["bulk_worker"], "codex_sub:gpt-6.2-sol@high")
        self.assertEqual(small.lineup["model_overrides"]["micro_orchestrator"], "codex_sub:gpt-6.2-sol@high")
        self.assertEqual(small.lineup["model_overrides"]["brainstorm_and_final_gate"], "claude_sub:claude-opus-5-5@medium")
        self.assertEqual(small.lineup["size"], "small")

        medium = recommend_workflow("medium", self.snapshot)
        self.assertEqual((medium.mode, medium.preset, medium.reason_code),
                         ("overnight", None, "medium_relay"))
        self.assertEqual(medium.lineup["roles"]["tactical_planner"], "claude_sub")
        self.assertEqual(medium.lineup["roles"]["bulk_worker"], "dsh_opencode")
        large = recommend_workflow("large", self.snapshot)
        self.assertEqual((large.mode, large.preset, large.reason_code),
                         ("panel", None, "large_panel"))
        validate_launch_selection(large.mode, self.snapshot, lineup=large.lineup)

    def test_missing_synthesizer_key_falls_back_and_launch_rejects(self) -> None:
        snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(("claude",), http_key=False))
        result = recommend_workflow("large", snapshot)
        self.assertEqual((result.mode, result.preset, result.fallback), ("overnight", None, True))
        self.assertIsNone(result.panel_synthesizer)
        # reason_code is the arrangement; the panel blocker is a note right after it.
        self.assertEqual(result.reason_code, "large_relay")
        self.assertEqual(result.explanation_codes[2], "synthesizer_credentials_missing")
        self.assertTrue(all(provider == "claude_sub" for provider in result.lineup["roles"].values()))
        with self.assertRaises(LaunchSelectionError) as caught:
            validate_launch_selection("panel", snapshot)
        self.assertIn("synthesizer_credentials_missing", caught.exception.codes)
        self.assertIn("gemini_http", str(caught.exception))

    def test_one_ready_panelist_is_enough_to_launch_but_not_to_recommend(self) -> None:
        # The engine skips a failed specialist, so launch preflight still accepts one ready
        # panelist; the recommendation only proposes the panel when every panelist is ready.
        snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(("claude",), http_key=True))
        result = recommend_workflow("large", snapshot)
        self.assertEqual(result.mode, "overnight")
        self.assertIn("panelist_not_ready", result.explanation_codes)
        self.assertEqual(result.missing_panelists, ("codex_sub",))
        ready = {provider.provider_id for provider in snapshot.providers if provider.provider_ready and provider.credential_ready}
        self.assertLessEqual(set(result.lineup["roles"].values()), ready)
        validate_launch_selection("panel", snapshot, lineup=result.lineup)

    def test_missing_panelists_and_synthesizer_are_both_explained(self) -> None:
        snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(("dsh",), http_key=False))
        result = recommend_workflow("large", snapshot)
        self.assertEqual(result.mode, "overnight")
        self.assertIn("synthesizer_credentials_missing", result.explanation_codes)
        self.assertIn("panelist_unavailable", result.explanation_codes)
        self.assertEqual(rejection_codes("panel", snapshot), ("synthesizer_credentials_missing", "panelist_unavailable"))

    def test_unknown_or_missing_size_uses_medium_policy(self) -> None:
        for size in (None, "", "huge", "MEDIUM"):
            with self.subTest(size=size):
                result = recommend_workflow(size, self.snapshot)
                self.assertEqual((result.size, result.mode, result.preset), ("medium", "overnight", None))
                # Only direct callers can omit the size; Guided always passes a model or estimated size.
                self.assertEqual(result.explanation_codes, ("size_defaulted_to_medium", "medium_relay"))
                self.assertFalse(result.fallback)

    def test_recommendation_is_pure_deterministic_and_never_mutates_its_inputs(self) -> None:
        original = deepcopy(self.snapshot)
        previous = deepcopy(recommend_workflow("small", self.snapshot).lineup)
        previous_original = deepcopy(previous)
        expected = asdict(recommend_workflow("medium", self.snapshot, previous_lineup=previous))
        with patch("vibebaton.cli_registry.scan_host_clis", side_effect=AssertionError("scan")), \
             patch("vibebaton.presets.list_presets", side_effect=AssertionError("preset read")):
            for _ in range(5):
                self.assertEqual(asdict(recommend_workflow("medium", self.snapshot, previous_lineup=previous)), expected)
        self.assertEqual(self.snapshot, original)
        self.assertEqual(previous, previous_original)

    def test_previous_lineup_is_preserved_and_size_comparison_is_explicit(self) -> None:
        # Only a team the user changed by hand ("customized") is kept in full; an untouched one
        # is the base for medium/large and is replaced by the lean team for small.
        previous = deepcopy(recommend_workflow("small", self.snapshot).lineup)
        previous["future_metadata"] = {"keep": [1, 2]}
        previous["customized"] = True
        result = recommend_workflow("large", self.snapshot, previous_lineup=previous)
        self.assertEqual(result.lineup, previous)
        self.assertIsNot(result.lineup, previous)
        self.assertTrue(result.size_changed)
        self.assertTrue(asdict(result)["size_changed"])
        self.assertEqual(result.reason_code, "custom_lineup_kept")
        self.assertFalse(recommend_workflow("small", self.snapshot, previous_lineup=previous).size_changed)
        legacy = {"roles": dict(previous["roles"]), "model_overrides": dict(previous["model_overrides"])}
        legacy_result = recommend_workflow("large", self.snapshot, previous_lineup=legacy)
        self.assertIsNone(legacy_result.size_changed)
        self.assertEqual(legacy_result.lineup, {**legacy, "size": "large", "budget": "balanced"})
        # For the following iteration, retain the assignments and associate the
        # immediately preceding recommendation's size with the supplied lineup.
        next_previous = deepcopy(result.lineup)
        next_previous["size"] = result.size
        self.assertFalse(recommend_workflow("large", self.snapshot, previous_lineup=next_previous).size_changed)
        self.assertTrue(recommend_workflow("medium", self.snapshot, previous_lineup=next_previous).size_changed)

    def test_unready_or_inconsistent_previous_lineup_is_replaced(self) -> None:
        previous = deepcopy(recommend_workflow("small", self.snapshot).lineup)
        degraded = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(("claude",), http_key=False))
        result = recommend_workflow("medium", degraded, previous_lineup=previous)
        self.assertTrue(result.size_changed)
        self.assertNotEqual(result.lineup["roles"], previous["roles"])
        self.assertEqual(set(result.lineup["roles"].values()), {"claude_sub"})
        inconsistent = deepcopy(self.snapshot.default_lineup)
        inconsistent["model_overrides"]["tactical_planner"] = "dsh_opencode:flash"
        result = recommend_workflow("medium", self.snapshot, previous_lineup=inconsistent)
        self.assertNotEqual(result.lineup, inconsistent)
        self.assertNotIn("custom_lineup_kept", result.explanation_codes)

    def test_panel_revalidated_even_when_previous_lineup_is_preserved(self) -> None:
        snapshot = replace(self.snapshot, synthesizer_provider="gemini_http", providers=tuple(
            replace(provider, credential_ready=False) if provider.provider_id == "gemini_http" else provider
            for provider in self.snapshot.providers
        ))
        prior = {"roles": {name: "claude_sub" for name in self.cfg.roles}, "model_overrides": {}, "size": "medium",
                 "customized": True}
        result = recommend_workflow("large", snapshot, previous_lineup=prior)
        self.assertEqual(result.lineup, prior)
        self.assertTrue(result.size_changed)
        self.assertEqual(result.mode, "overnight")
        self.assertEqual(result.explanation_codes[1:], ("custom_lineup_kept", "synthesizer_credentials_missing"))

    def test_no_ready_provider_or_model_never_produces_a_lineup(self) -> None:
        empty = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(()))
        result = recommend_workflow("medium", empty)
        self.assertIsNone(result.lineup)
        self.assertTrue(result.fallback)
        self.assertEqual(result.explanation_codes[-1], "no_ready_provider")
        cfg = parse_config_dict({"providers": {"gemini_http": {"type": "http", "api_key_env": "GEMINI_API_KEY"}},
                                 "roles": {"bulk_worker": {"provider": "not_configured", "model": "other"}}})
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=example_scan((), http_key=True))
        # The config has no model for gemini_http, but the setup step's catalog pick supplies an
        # explicit one, so a ready team exists.
        self.assertEqual(recommend_workflow("medium", snapshot).lineup["roles"], {"bulk_worker": "gemini_http"})
        self.assertNotIn("no_ready_provider", recommend_workflow("medium", snapshot).explanation_codes)
        previous = {"roles": {"bulk_worker": "gemini_http"}, "model_overrides": {}, "size": "small"}
        # A previous team without a resolvable model is not reused; the catalog team replaces it.
        self.assertEqual(recommend_workflow("medium", snapshot, previous_lineup=previous).lineup["model_overrides"],
                         {"bulk_worker": "gemini_http:gemini-4-hydrogen@high"})  # no feed flags: low/medium/high
        self.assertEqual(rejection_codes("overnight", snapshot, lineup=previous), ("lineup_unavailable",))
        # An explicit model for that ready provider remains a valid user choice.
        previous["model_overrides"]["bulk_worker"] = "gemini_http:gemini-explicit"
        self.assertEqual(recommend_workflow("medium", snapshot, previous_lineup=previous).lineup,
                         {**previous, "size": "medium", "budget": "balanced"})

    def test_missing_lean_team_is_reported(self) -> None:
        # With only Claude ready the lean team runs execution on Claude's standard model; the note appears
        # only when no lean team can be built at all.
        snapshot = build_readiness_snapshot(Path("."), self.cfg, scan_result=example_scan(("claude",)))
        result = recommend_workflow("small", snapshot)
        self.assertEqual(result.lineup["model_overrides"]["bulk_worker"], "claude_sub:claude-sonnet-5-5@high")
        self.assertEqual(result.explanation_codes, ("size_from_model", "small_eco"))
        result = recommend_workflow("small", replace(snapshot, eco_lineup=None))
        self.assertEqual(result.explanation_codes, ("size_from_model", "small_eco", "eco_model_unavailable"))
        self.assertTrue(result.fallback)


class SnapshotAndLaunchTests(unittest.TestCase):
    def test_all_shipped_provider_ids_and_dsh_local_profile_are_recognised(self) -> None:
        cfg = example_config()
        scan = example_scan(("agy", "gemini", "claude", "codex", "dsh"), http_key=True, keys=("OPENCODE_API_KEY",))
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=scan)
        self.assertEqual([p.provider_id for p in snapshot.providers], list(cfg.providers))
        self.assertTrue(all(p.provider_ready and p.credential_ready for p in snapshot.providers))
        self.assertEqual(snapshot.synthesizer_provider, "gemini_http")
        self.assertEqual(snapshot.panelist_providers, ("claude_sub", "codex_sub"))
        self.assertNotIn("scanned_at", repr(snapshot))

    def test_recommendation_names_the_panel_specialists(self) -> None:
        cfg = example_config()
        scan = example_scan(("agy", "gemini", "claude", "codex", "dsh"), http_key=True)
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=scan)
        members = build_default_panel_settings(cfg).members if not cfg.panel.members else cfg.panel.members
        expected = tuple(
            {"id": m.id, "perspective": m.perspective, "provider": m.provider, "model": m.model} for m in members
        )
        self.assertTrue(expected)
        self.assertEqual(snapshot.panel_members, expected)
        for size in ("small", "large"):
            self.assertEqual(recommend_workflow(size, snapshot).panelists, expected)

    def test_recommendation_serializes_the_synthesizer_for_panel_mode(self) -> None:
        cfg = example_config()
        scan = example_scan(("claude", "codex"), http_key=True)
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=scan)
        panel = recommend_workflow("large", snapshot)
        self.assertEqual(panel.mode, "panel")
        self.assertEqual(asdict(panel)["panel_synthesizer"], {
            "provider": "gemini_http", "model": "gemini-4-neon-high",
        })
        for size in ("small", "medium"):
            with self.subTest(size=size):
                relay = recommend_workflow(size, snapshot)
                self.assertEqual(relay.mode, "overnight")
                self.assertIsNone(asdict(relay)["panel_synthesizer"])

    def test_ready_driver_must_match_configured_binary_and_cli_auth_status(self) -> None:
        cfg = example_config()
        cfg.providers["dsh_opencode"].command = ["dsh"]
        scan = example_scan(("opencode", "codex"))
        codex = next(entry for entry in scan["drivers"] if entry["id"] == "codex")
        codex["status"] = "installed_unauthenticated"
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=scan)
        by_name = {p.provider_id: p for p in snapshot.providers}
        self.assertFalse(by_name["dsh_opencode"].provider_ready)
        self.assertTrue(by_name["codex_sub"].provider_ready)
        self.assertFalse(by_name["codex_sub"].credential_ready)
        self.assertIsNone(recommend_workflow("medium", snapshot).lineup)

    def test_host_native_configured_role_is_remapped_to_a_real_ready_provider(self) -> None:
        cfg = example_config()
        cfg.roles["brainstorm_and_final_gate"].provider = "host_native"
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=example_scan(("dsh",), keys=("OPENCODE_API_KEY",)))
        result = recommend_workflow("medium", snapshot)
        self.assertEqual(set(result.lineup["roles"].values()), {"dsh_opencode"})
        # The setup step's tiered pick for the only ready provider; deepseek-v4.1-flash does not
        # support medium on dsh_opencode, so it takes the nearest supported level (low/high tie -> low).
        self.assertEqual(result.lineup["model_overrides"]["brainstorm_and_final_gate"],
                         "dsh_opencode:deepseek-v4.1-flash@low")

    def test_live_scanner_reads_credentials_without_exposing_values(self) -> None:
        cfg = example_config()
        with tempfile.TemporaryDirectory() as directory:
            credentials_path = Path(directory) / "credentials.json"
            credentials_path.write_text(json.dumps({
                "GEMINI_API_KEY": "private-example-value", "OPENCODE_API_KEY": "private-opencode-value",
            }), encoding="utf-8")
            with patch.dict("os.environ", {}, clear=True), \
                 patch("vibebaton.cli_registry.resolve_cli_binary", side_effect=lambda binary: f"C:/fake/{binary}.cmd"), \
                 patch("vibebaton.cli_registry._probe", return_value=(0, "ok")):
                snapshot = build_readiness_snapshot(Path(directory), cfg, credentials_path)
        self.assertTrue(next(p for p in snapshot.providers if p.provider_id == "gemini_http").credential_ready)
        self.assertTrue(next(p for p in snapshot.providers if p.provider_id == "dsh_opencode").credential_ready)
        self.assertNotIn("private-example-value", repr(snapshot))
        self.assertNotIn("private-opencode-value", repr(snapshot))
        self.assertEqual(recommend_workflow("large", snapshot).mode, "panel")

    def test_http_key_and_url_are_independent_preflight_flags(self) -> None:
        cfg = example_config()
        cfg.providers["gemini_http"].base_url = "https://example.test:bad/v1"
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=example_scan(("claude",), http_key=True))
        http = next(p for p in snapshot.providers if p.provider_id == "gemini_http")
        self.assertFalse(http.provider_ready)
        self.assertTrue(http.credential_ready)
        self.assertIn("synthesizer_provider_unavailable", recommend_workflow("large", snapshot).explanation_codes)
        with self.assertRaises(LaunchSelectionError):
            validate_launch_selection("panel", snapshot)

    def test_effective_default_panel_and_unready_primary_member_are_checked(self) -> None:
        cfg = example_config()
        cfg.panel.members.clear()
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=example_scan(("claude", "dsh"),
                                                                                       keys=("OPENCODE_API_KEY",)))
        # Without members of the user's own, the panel is picked from the ready providers only
        # (it used to list unready ones too), and the unready configured synthesizer is replaced.
        self.assertEqual(set(snapshot.panelist_providers), {"claude_sub", "dsh_opencode"})
        self.assertEqual(snapshot.synthesizer_provider, "claude_sub")
        result = recommend_workflow("large", snapshot)
        self.assertEqual(result.mode, "panel")
        self.assertEqual(result.panel_synthesizer, {
            "provider": "claude_sub", "model": snapshot.panel_plan["synthesizer_model"],
        })
        validate_launch_selection("panel", snapshot)

        cfg = example_config()
        member = cfg.panel.members[0]
        from vibebaton.config import FallbackTarget
        member.fallback.append(FallbackTarget("dsh_opencode", "deepseek-v4.1-flash@max"))
        snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=example_scan(("dsh",), http_key=True))
        # The engine only walks this fallback for specific results, so it cannot
        # make an unready primary panelist a reliable preflight success.
        self.assertNotIn("dsh_opencode", snapshot.panelist_providers)
        self.assertIn("panelist_unavailable", recommend_workflow("large", snapshot).explanation_codes)
        self.assertEqual(rejection_codes("panel", snapshot), ("panelist_unavailable",))

    def test_launch_rejects_stale_unready_lineup_and_bad_mode(self) -> None:
        snapshot = ReadinessSnapshot(
            providers=(ProviderReadiness("claude_sub", "cli", True, True),),
            panelist_providers=("claude_sub",), synthesizer_provider="claude_sub",
        )
        bad = {"roles": {"bulk_worker": "claude_sub"}, "model_overrides": {"bulk_worker": "codex_sub:model"}}
        self.assertEqual(rejection_codes("panel", snapshot, lineup=bad), ("lineup_unavailable",))
        self.assertEqual(rejection_codes("other", snapshot), ("invalid_mode",))
        malformed = {"roles": {"bulk_worker": []}, "model_overrides": {}}
        self.assertEqual(rejection_codes("panel", snapshot, lineup=malformed), ("lineup_unavailable",))

    def test_rescan_auth_decision_checks_required_api_keys_for_cli_without_auth_cmd(self) -> None:
        cfg = parse_config_dict({
            "providers": {
                "dsh_deepseek": {"command": ["dsh"]},
            },
            "roles": {
                "bulk_worker": {"provider": "dsh_deepseek", "model": "deepseek-v4.1-flash"},
            },
        })
        payload = {"reason": "auth_expired", "provider": "dsh_deepseek"}
        with tempfile.TemporaryDirectory() as directory:
            credentials_path = Path(directory) / "credentials.json"
            credentials_path.write_text("{}", encoding="utf-8")
            with patch.dict("os.environ", {}, clear=True), \
                 patch("vibebaton.cli_registry.resolve_cli_binary", return_value="C:/fake/dsh.cmd"), \
                 patch("vibebaton.cli_registry._probe", return_value=(0, "dsh 1.0")), \
                 patch("vibebaton.credentials.read_dsh_credential_refs", return_value=frozenset()):
                issue = rescan_auth_decision(payload, Path(directory), cfg, credentials_path)
                self.assertEqual(issue, {
                    "provider": "dsh_deepseek",
                    "reason": "missing_key",
                    "login_cmd": None,
                    "api_key_env": "DEEPSEEK_API_KEY",
                })
                credentials_path.write_text(json.dumps({"DEEPSEEK_API_KEY": "test-deepseek-key"}), encoding="utf-8")
                self.assertIsNone(rescan_auth_decision(payload, Path(directory), cfg, credentials_path))

    def test_discovered_dsh_provider_matches_registry_in_snapshot_and_rescan(self) -> None:
        discovered = "dsh_custom_discovered"
        cfg = parse_config_dict({
            "providers": {
                discovered: {"command": ["dsh"]},
            },
            "roles": {
                "bulk_worker": {"provider": discovered, "model": "deepseek-v4.1-flash"},
            },
        })
        orig_ids = cli_registry._driver_provider_ids

        def fake_driver_ids(driver):
            ids = orig_ids(driver)
            return (*ids, discovered) if driver["id"] == "dsh" else ids

        missing_scan = example_scan(())
        with patch("vibebaton.cli_registry._driver_provider_ids", side_effect=fake_driver_ids), \
             patch("vibebaton.credentials.probe_role_or_provider", return_value={"ok": True}) as probe:
            snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=missing_scan)
            provider = next(p for p in snapshot.providers if p.provider_id == discovered)
            self.assertFalse(provider.provider_ready)
            self.assertFalse(provider.credential_ready)
            probe.assert_not_called()

            ready_scan = example_scan(("dsh",))
            ready_snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=ready_scan)
            ready_provider = next(p for p in ready_snapshot.providers if p.provider_id == discovered)
            self.assertTrue(ready_provider.provider_ready)
            self.assertTrue(ready_provider.credential_ready)
            probe.assert_not_called()

            with patch("vibebaton.cli_registry.rescan_drivers", return_value=missing_scan):
                issue = rescan_auth_decision(
                    {"reason": "auth_expired", "provider": discovered}, Path("."), cfg,
                )
            self.assertIsNotNone(issue)
            self.assertEqual(issue["provider"], discovered)
            self.assertEqual(issue["reason"], "not_installed")
            probe.assert_not_called()

    def test_facts_only_matches_the_full_snapshot_without_team_work(self) -> None:
        cfg = example_config()
        cfg.roles["brainstorm_and_final_gate"].model = "gemini-custom@high"
        bundled = model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)
        for ready, models in ((("agy", "claude"), None), (("agy", "dsh"), bundled[:3]), (("agy",), []), ((), bundled)):
            with self.subTest(ready=ready, models=models and len(models)):
                options = {"scan_result": example_scan(ready), "models": models}
                full = build_readiness_snapshot(Path("."), cfg, **options)
                with patch.multiple(workflow_recommend, **dict.fromkeys(
                    ("resolve_panel", "_tiered_lineup", "_host_lineup", "_configured_override"),
                    Mock(side_effect=AssertionError("team work")),
                )):
                    facts = build_readiness_snapshot(Path("."), cfg, facts_only=True, **options)
                self.assertEqual(facts, ReadinessSnapshot(full.providers, catalog=full.catalog, chosen_roles=full.chosen_roles))
                self.assertEqual("brainstorm_and_final_gate" in facts.chosen_roles, bool(ready))
                self.assertEqual(facts.catalog == (), models == [])

    def test_custom_cli_probes_are_bounded_ordered_and_never_cover_registered_tools(self) -> None:
        cfg = example_config()  # claude_sub is signed out and codex_sub runs another command
        cfg.providers["codex_sub"].command = ["other"]
        scan = example_scan(("codex",))
        next(entry for entry in scan["drivers"] if entry["id"] == "claude").update(
            status="installed_unauthenticated", binary_path="C:/fake/claude.cmd")
        with patch.object(workflow_recommend, "ThreadPoolExecutor", wraps=ThreadPoolExecutor) as pool:
            build_readiness_snapshot(Path("."), cfg, scan_result=scan)
            pool.assert_not_called()
            names = [f"custom_{number}" for number in range(8)]
            custom = parse_config_dict({"providers": {name: {"command": [name]} for name in names}}).providers
            cfg.providers = {**dict(list(custom.items())[:5]), **cfg.providers, **custom}
            four_running = threading.Barrier(4)  # each probe waits for three others, so serial probes fail here

            def probe(_cfg, *, provider, credentials_path):
                four_running.wait(timeout=10)
                return {"ok": provider != "custom_2"}

            with patch("vibebaton.credentials.probe_role_or_provider", side_effect=probe) as probed:
                snapshot = build_readiness_snapshot(Path("."), cfg, scan_result=scan)
            pool.assert_called_once_with(max_workers=4)
        self.assertEqual(sorted(call.kwargs["provider"] for call in probed.call_args_list), names)
        self.assertEqual([facts.provider_id for facts in snapshot.providers], list(cfg.providers))
        self.assertEqual(set(workflow_recommend._ready_providers(snapshot)), set(names) - {"custom_2"})

    def test_chosen_role_specs_accepts_single_pass_ready_iterable(self) -> None:
        cfg = parse_config_dict({
            "providers": {
                "claude_sub": {"command": ["claude"]},
                "codex_sub": {"command": ["codex"]},
            },
            "roles": {
                "tactical_planner": {"provider": "claude_sub", "model": "claude-sonnet-4-6@high"},
                "critical_executor": {"provider": "claude_sub", "model": "claude-sonnet-4-6@medium"},
                "bulk_worker": {"provider": "codex_sub", "model": "gpt-5.3-codex@medium"},
            },
        })
        catalog = model_catalog.ensure_resolved(list(model_catalog.BUNDLED_MODELS))
        ready_iter = (name for name in ("claude_sub", "codex_sub"))
        specs = chosen_role_specs(cfg, ready_iter, catalog)
        self.assertIn("tactical_planner", specs)
        self.assertIn("critical_executor", specs)
        self.assertIn("bulk_worker", specs)


class PlanFlowTests(unittest.TestCase):
    def test_only_a_small_non_panel_run_with_a_runnable_check_is_lean(self) -> None:
        runnable = "# Tiny\n\n## Verification & Acceptance Criteria\n\n1. Tests pass.\n\n```bash\npytest -q\n```\n"
        prose = "# Tiny\n\n## Verification & Acceptance Criteria\n\n1. `pytest -q` passes.\n"
        for args, switch, expected in (
            (("small", "overnight", runnable), {}, ("lean", "small_rfc_has_verification")),
            (("small", "interactive", runnable), {"lean_flow": True}, ("lean", "small_rfc_has_verification")),
            (("small", "panel", runnable), {}, ("full", "panel_mode")),
            (("small", "panel", runnable), {"lean_flow": False}, ("full", "panel_mode")),
            (("small", "overnight", runnable), {"lean_flow": False}, ("full", "lean_flow_off")),
            (("small", "overnight", prose), {}, ("full", "no_verification_command")),
            (("medium", "overnight", runnable), {}, ("full", "size_not_small")),
            (("large", "panel", runnable), {}, ("full", "size_not_small")),
            ((None, "overnight", runnable), {"lean_flow": True}, ("full", "size_not_small")),
        ):
            with self.subTest(size=args[0], mode=args[1], **switch):
                self.assertEqual(plan_flow(*args, **switch), expected)


if __name__ == "__main__":
    unittest.main()

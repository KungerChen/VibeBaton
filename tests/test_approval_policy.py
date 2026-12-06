"""Golden examples for the approval policy contract and its persisted snapshots."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.approval_policy_fixtures import assert_event_payloads, make_repo_with_policy, stub_executor, stub_reviewer
from vibebaton.approval_policy import (
    ALLOWED_APPROVAL_GATES,
    APPROVAL_PRESETS,
    KNOWN_DISABLED_PRESETS,
    ApprovalPolicy,
    derive_preset,
    normalize_gates,
    resolve_launch_policy,
    resolve_preset_name,
)
from vibebaton.config import PolicySettings, approval_policy_of, find_config_path, load_config
from vibebaton.db import StateStore

_LOGGER = "vibebaton.approval_policy"
_LEGACY_GATES = ("rfc_signoff", "plan_amendment", "final_merge")
_MIGRATED_GATES = ("task_scope_amendment", "milestone_amendment", "final_merge")
_UPDATE_EVENT = "approval_policy_updated"


class ApprovalGateTests(unittest.TestCase):
    def test_legacy_gates_expand_to_custom_with_one_deprecation_warning(self) -> None:
        with self.assertLogs(_LOGGER, level="WARNING") as caught:
            gates = normalize_gates(list(_LEGACY_GATES))

        self.assertEqual(gates, _MIGRATED_GATES)
        self.assertEqual(derive_preset(gates), "custom")
        (warning,) = caught.records
        self.assertEqual(warning.levelname, "WARNING")
        self.assertIn("rfc_signoff", warning.getMessage())
        self.assertIn("deprecated", warning.getMessage())

    def test_presets_use_canonical_order_and_deduplicate_gates(self) -> None:
        self.assertEqual(ALLOWED_APPROVAL_GATES, (
            "task_scope_amendment", "milestone_amendment", "milestone_signoff", "final_merge",
        ))
        self.assertEqual(APPROVAL_PRESETS, {
            "step_by_step": ALLOWED_APPROVAL_GATES,
            "smart_guard": ("milestone_amendment", "final_merge"),
            "final_gate_only": ("final_merge",),
        })
        for name, gates in APPROVAL_PRESETS.items():
            with self.subTest(preset=name):
                self.assertEqual(resolve_preset_name(name), gates)
                self.assertEqual(normalize_gates(list(reversed(gates)) * 2), gates)
                self.assertEqual(derive_preset(gates), name)

    def test_disabled_and_unknown_preset_names_raise_value_error(self) -> None:
        self.assertEqual(KNOWN_DISABLED_PRESETS, ("full_auto",))
        with self.assertRaisesRegex(ValueError, "full_auto.*final_merge is mandatory this phase"):
            resolve_preset_name("full_auto")
        with self.assertRaisesRegex(ValueError, "Unknown approval preset.*custom"):
            resolve_preset_name("custom")


class ProjectPolicyTests(unittest.TestCase):
    def test_missing_config_key_defaults_to_smart_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo_with_policy(Path(tmp), None)
            policies = load_config(find_config_path(repo)).policies

        gates = APPROVAL_PRESETS["smart_guard"]
        self.assertEqual(tuple(PolicySettings().require_human_approval_at), gates)
        self.assertEqual(tuple(policies.require_human_approval_at), gates)
        self.assertEqual(approval_policy_of(policies), {"gates": list(gates), "preset": "smart_guard"})

    def test_loading_explicit_legacy_gates_preserves_the_amendment_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo_with_policy(Path(tmp), _LEGACY_GATES)
            with self.assertLogs(_LOGGER, level="WARNING") as caught:
                policies = load_config(find_config_path(repo)).policies

        self.assertEqual(policies.require_human_approval_at, list(_MIGRATED_GATES))
        self.assertEqual(approval_policy_of(policies), {"gates": list(_MIGRATED_GATES), "preset": "custom"})
        self.assertEqual(len(caught.records), 1)
        self.assertIn("rfc_signoff", caught.records[0].getMessage())

    def test_invalid_gate_values_are_rejected_by_the_normalizer_and_toml_loader(self) -> None:
        cases = (
            (["unknown_gate", "final_merge"], "Unknown approval gates.*unknown_gate"),
            (["final_merge", 7], "list of strings"),
            (["milestone_amendment"], "final_merge is mandatory this phase"),
            ([], "final_merge is mandatory this phase"),
            ("smart_guard", "list of strings"),
            ("full_auto", "full_auto.*final_merge is mandatory this phase"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baton.toml"
            for raw, error in cases:
                with self.subTest(raw=raw):
                    with self.assertRaisesRegex(ValueError, error):
                        normalize_gates(raw)
                    path.write_text(
                        f"[policies]\nrequire_human_approval_at = {json.dumps(raw)}\n",
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(ValueError, f"policies\\.require_human_approval_at.*{error}"):
                        load_config(path)


class LaunchPolicyTests(unittest.TestCase):
    def test_launch_defaults_follow_the_mode_and_project_gate_set(self) -> None:
        cases = (
            ("interactive", ALLOWED_APPROVAL_GATES, "step_by_step", "legacy_interactive"),
            ("overnight", _MIGRATED_GATES, "custom", "project_default"),
            ("panel", _MIGRATED_GATES, "custom", "project_default"),
        )
        for mode, gates, preset, source in cases:
            with self.subTest(mode=mode):
                expected = ApprovalPolicy(gates, preset, 1, "run_baseline", source)
                self.assertEqual(resolve_launch_policy(mode, None, _MIGRATED_GATES), expected)

    def test_explicit_name_or_array_takes_precedence_in_each_mode(self) -> None:
        expected = ApprovalPolicy(("final_merge",), "final_gate_only", 1, "run_baseline", "explicit")
        for mode in ("interactive", "overnight", "panel"):
            for explicit in ("final_gate_only", ["final_merge"]):
                with self.subTest(mode=mode, explicit=explicit):
                    policy = resolve_launch_policy(mode, explicit, _MIGRATED_GATES)
                    self.assertEqual(policy, expected)
        with self.assertRaisesRegex(ValueError, "full_auto.*final_merge"):
            resolve_launch_policy("interactive", "full_auto", _MIGRATED_GATES)
        with self.assertRaisesRegex(ValueError, "final_merge is mandatory this phase"):
            resolve_launch_policy("interactive", [], _MIGRATED_GATES)

    def test_policy_payload_round_trips_with_derived_preset(self) -> None:
        policy = resolve_launch_policy("overnight", "smart_guard", _MIGRATED_GATES)
        payload = json.loads(json.dumps(policy.to_dict()))
        self.assertEqual(payload, {
            "gates": ["milestone_amendment", "final_merge"],
            "preset": "smart_guard",
            "version": 1,
            "scope": "run_baseline",
            "source": "explicit",
        })
        self.assertEqual(ApprovalPolicy.from_dict(payload), policy)
        self.assertEqual(ApprovalPolicy.from_dict({**payload, "preset": "step_by_step"}), policy)


class PolicyEventTests(unittest.TestCase):
    def test_store_reads_highest_versions_across_the_complete_run_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo_with_policy(Path(tmp), APPROVAL_PRESETS["smart_guard"])
            rfc = repo / ".baton" / "00_RFC.md"
            store = StateStore(repo / ".baton" / "state.sqlite")
            run_id = store.create_run(repo, rfc)
            self.assertIsNone(store.effective_approval_policy(run_id))
            self.assertIsNone(store.latest_baseline_approval_policy(run_id))
            self.assertEqual(store.next_policy_version(run_id), 1)

            project_gates = load_config(find_config_path(repo)).policies.require_human_approval_at
            initial = resolve_launch_policy("overnight", None, project_gates)
            baseline = replace(resolve_launch_policy("overnight", "step_by_step", project_gates), version=4)
            ephemeral = replace(resolve_launch_policy("overnight", "final_gate_only", project_gates),
                                version=12, scope="run_ephemeral")
            snapshots = [initial, baseline, ephemeral, replace(initial, version=3)]
            for snapshot in snapshots:
                store.log_event(run_id, _UPDATE_EVENT, payload=snapshot.to_dict())
            store.log_event(run_id, "human_decision", payload={"version": 100})
            other_run = store.create_run(repo, rfc)
            store.log_event(other_run, _UPDATE_EVENT, payload=replace(ephemeral, version=101).to_dict())

            assert_event_payloads(self, store, run_id, _UPDATE_EVENT, [policy.to_dict() for policy in snapshots])
            self.assertEqual(store.effective_approval_policy(run_id), ephemeral)
            self.assertEqual(store.latest_baseline_approval_policy(run_id), baseline)
            self.assertEqual(store.next_policy_version(run_id), 13)
            self.assertIsNone(store.latest_baseline_approval_policy(other_run))

            new_baseline = replace(baseline, version=13)
            store.log_event(run_id, _UPDATE_EVENT, payload=new_baseline.to_dict())
            self.assertEqual(store.effective_approval_policy(run_id), new_baseline)
            self.assertEqual(store.latest_baseline_approval_policy(run_id), new_baseline)
            self.assertEqual(store.next_policy_version(run_id), 14)


class OfflineHarnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_stub_models_write_outputs_and_return_scripted_reviews(self) -> None:
        executor = stub_executor({"out/check.txt": "checked\n"})
        reviewer = stub_reviewer({"verdict": "PLAN_AMENDMENT"}, {"verdict": "PASS"})

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            result, actor = await executor(workdir=workdir, prompt="Write out/check.txt")
            self.assertEqual((result.exit_code, actor), (0, "stub:fixture"))
            self.assertEqual((workdir / "out/check.txt").read_text(encoding="utf-8"), "checked\n")

            first, _ = await reviewer(workdir=workdir, prompt="Review the output")
            second, _ = await reviewer(workdir=workdir, prompt="Review the changed scope")
            self.assertEqual([json.loads(result.text)["verdict"] for result in (first, second)],
                             ["PLAN_AMENDMENT", "PASS"])
            self.assertEqual(reviewer.await_args_list[-1].kwargs["prompt"], "Review the changed scope")


if __name__ == "__main__":
    unittest.main()

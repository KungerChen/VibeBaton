"""Phase 33 AC01、AC13 的配置、发车和修订契约。"""

import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.config import UnattendedSettings, find_config_path, load_config, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.unattended import (
    NO_LIMITS, SNAPSHOT_EVENT, PhaseLimits, UnattendedSnapshot, inherit_snapshot, launch_snapshot, read_snapshot,
)


class UnattendedConfigTests(unittest.TestCase):
    def test_existing_projects_are_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            template = load_config(find_config_path(Path(directory)))
        for cfg in (template, parse_config_dict({}), parse_config_dict({"unattended": {"enabled": False}})):
            self.assertEqual(cfg.unattended, UnattendedSettings(False, True, False))
            self.assertIsNone(launch_snapshot(cfg))

    def test_strict_table_and_unchanged_legacy_parsers(self) -> None:
        for invalid in (None, [], {"enabled": 1}, {"use_recommended_limits": "false"},
                        {"confirm_node_budget": None}, {"milestone_amendment": False}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "unattended"):
                parse_config_dict({"unattended": invalid})
        for table in ("limits", "diagnosis"):
            with self.subTest(table=table), self.assertRaisesRegex(ValueError, table):
                parse_config_dict({table: {"enabled": True}})

    def test_reference_only_and_legacy_settings_untouched(self) -> None:
        cfg = parse_config_dict({
            "unattended": {"enabled": True},
            "limits": {"max_invocations": 1},
            "diagnosis": {"auto_apply": False},
        })
        for size, expected in (
            ("small", (15, 90, 20, 6)), (None, (80, 700, 45, 18)), ("large", (230, 2300, 250, 80)),
        ):
            with self.subTest(size=size):
                snapshot = launch_snapshot(cfg, size=size)
                self.assertEqual(snapshot.warning, PhaseLimits(*expected))
                self.assertEqual(snapshot.limits, NO_LIMITS)
                self.assertEqual(snapshot.approval_policy.preset, "smart_guard")
                self.assertTrue(snapshot.confirm_node_budget)
                self.assertTrue(snapshot.auto_apply)
                self.assertFalse(snapshot.pause_after_plan)
                self.assertFalse(snapshot.use_recommended_limits)
        self.assertEqual(cfg.limits.max_invocations, 1)
        self.assertFalse(cfg.diagnosis.auto_apply)

    def test_launch_read_and_inherit(self) -> None:
        cfg = parse_config_dict({
            "unattended": {"enabled": True, "confirm_node_budget": False, "use_recommended_limits": True},
            "policies": {"require_human_approval_at": ["final_merge"]},
        })
        self.assertEqual(launch_snapshot(cfg).approval_policy.preset, "final_gate_only")
        policy = resolve_launch_policy("overnight", "step_by_step", [])
        root = launch_snapshot(cfg, policy, pause_after_plan=True, warning=PhaseLimits(3, 6, 9, 4),
                               limits=PhaseLimits(5, 10, 15, 6))
        self.assertFalse(root.confirm_node_budget)
        self.assertTrue(root.use_recommended_limits)
        self.assertTrue(root.pause_after_plan)
        self.assertEqual(root.approval_policy, policy)
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            store = StateStore(repo / "state.sqlite")
            rid = store.create_run(repo, repo / "rfc.md", approval_policy=policy)
            with store._connect() as conn:
                self.assertIsNone(inherit_snapshot(read_snapshot(conn, rid), policy))
                store._log_event_in_conn(conn, rid, SNAPSHOT_EVENT, payload=root.to_dict())
                self.assertEqual(read_snapshot(conn, rid), root)
            cfg.unattended = UnattendedSettings()
            self.assertIsNone(launch_snapshot(cfg))
            with store._connect() as conn:
                recorded = read_snapshot(conn, rid)
                self.assertEqual(recorded, root)
                store._log_event_in_conn(conn, rid, SNAPSHOT_EVENT, payload=root.to_dict())
                with self.assertRaisesRegex(ValueError, "Duplicate"):
                    read_snapshot(conn, rid)
        baseline = resolve_launch_policy("overnight", "final_gate_only", [])
        raised = replace(root.limits, max_invocations=8)
        child = inherit_snapshot(recorded, baseline, limits=raised)
        self.assertEqual(child, replace(root, approval_policy=baseline, limits=raised))
        self.assertEqual(inherit_snapshot(child, baseline), child)
        self.assertEqual(root.limits.max_invocations, 5)
        with self.assertRaises(FrozenInstanceError):
            child.limits.max_invocations = 9
        with self.assertRaises(FrozenInstanceError):
            child.confirm_node_budget = True

    def test_invalid_marker_cannot_fall_back_to_legacy(self) -> None:
        snapshot = launch_snapshot(parse_config_dict({"unattended": {"enabled": True}}))
        payload = snapshot.to_dict()
        with self.assertRaises(ValueError):
            replace(snapshot, limits=payload["limits"])
        with self.assertRaises(ValueError):
            replace(snapshot, approval_policy=replace(snapshot.approval_policy, gates=()))
        for patch in (
            {"metering_version": True}, {"metering_version": 2}, {"auto_apply": False},
            {"pause_after_plan": 1}, {"approval_policy": {**payload["approval_policy"], "gates": []}},
            {"limits": {}}, {"limits": {**payload["limits"], "max_reworks": -1}},
            {"warning": {**payload["warning"], "max_reported_cost_usd": float("nan")}},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                UnattendedSnapshot.from_dict({**payload, **patch})
        payload["limits"]["max_reworks"] = 10
        payload["approval_policy"]["gates"].clear()
        self.assertEqual(snapshot.limits.max_reworks, 0)
        self.assertIn("final_merge", snapshot.approval_policy.gates)

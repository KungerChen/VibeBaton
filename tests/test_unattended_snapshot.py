"""Phase 33 AC01、AC08、AC12、AC13 的创建事务和续跑边界。"""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests import test_web_server
from tests.approval_policy_fixtures import deskpilot_plan, make_repo_with_policy
from tests.readiness_fixtures import all_ready_host
from tests.test_approval_policy_web import _ApprovalPolicyWebCase
from tests.test_unattended_baseline import record
from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import RunStatus
from vibebaton.unattended import NO_LIMITS, REFERENCE, SNAPSHOT_EVENT


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = StateStore(self.root / "state.sqlite")
        self.rfc = self.root / "rfc.md"
        self.rfc.write_text("# Test", encoding="utf-8")
        self.config = self.root / "baton.toml"
        self.config.write_text("[unattended]\nenabled = true\n", encoding="utf-8")

    def test_non_git_rollback_replay_and_first_root(self) -> None:
        with self.store._connect() as conn:
            conn.execute("""
                CREATE TRIGGER reject_marker BEFORE INSERT ON events WHEN NEW.kind = 'unattended_snapshot'
                BEGIN SELECT RAISE(ABORT, 'marker rejected'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "marker rejected"):
            self.store.create_run(self.root, self.rfc, run_id="first")
        self.assertIsNone(self.store.get_run("first"))
        with self.store._connect() as conn:
            conn.execute("DROP TRIGGER reject_marker")
        rid = self.store.create_run(self.root, self.rfc, run_id="first", mode="interactive",
                                    approval_policy=resolve_launch_policy("interactive", None, []),
                                    guided_launch_selection={"lineup": {"size": "small"}})
        marker = self.store.unattended_snapshot(rid)
        self.assertTrue(marker.first_run)
        self.assertEqual(marker.warning, REFERENCE["small"])
        self.assertEqual(marker.limits, NO_LIMITS)
        self.assertEqual(marker.approval_policy.preset, "smart_guard")
        self.assertEqual(self.store.effective_approval_policy(rid), marker.approval_policy)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.store.create_run(self.root, self.rfc, run_id=rid)
        with self.assertRaisesRegex(ValueError, "only be recorded at launch"):
            self.store.log_event(rid, SNAPSHOT_EVENT, payload=marker.to_dict())
        with self.assertRaisesRegex(ValueError, "warning thresholds"):
            replace(marker, limits=REFERENCE["small"])
        self.assertEqual(self.store.unattended_snapshot(rid), marker)
        self.store.update_run_status(rid, RunStatus.FAILED)
        self.store.archive_run(rid)
        second = self.store.create_run(self.root, self.rfc)
        self.assertFalse(self.store.unattended_snapshot(second).first_run)

    def test_legacy_parent_stays_unmarked_and_consumes_first(self) -> None:
        self.config.write_text("", encoding="utf-8")
        parent = self.store.create_run(self.root, self.rfc)
        self.store.set_run_result_sha(parent, "a" * 40)
        self.config.write_text("[unattended]\nenabled = true", encoding="utf-8")
        child = self.store.create_lineage_run(
            self.root, "child", parent_run_id=parent, mode="overnight", plan_path=None,
            model_overrides=None, prepare=lambda row: (self.rfc, row["result_sha"]),
        )
        self.assertIsNone(self.store.unattended_snapshot(child))
        self.store.update_run_status(child, RunStatus.FAILED)
        rid = self.store.create_run(self.root, self.rfc)
        self.assertFalse(self.store.unattended_snapshot(rid).first_run)

    def test_git_revision_chain_and_resume_ignore_changed_defaults(self) -> None:
        repo = make_repo_with_policy(self.root, None)
        config = repo / ".baton/baton.toml"
        base = config.read_text(encoding="utf-8")
        config.write_text(base + "[unattended]\nenabled = true\nconfirm_node_budget = false", encoding="utf-8")
        engine = OrchestrationEngine(repo, HotReloadConfig(config), self.store)
        with patch("vibebaton.engine.record_model_upgrades"):
            parent = engine.create_run(self.rfc, guided_launch_selection={"pause_after_plan": True})
            chain = [parent]
            marker = self.store.unattended_snapshot(parent)
            self.assertTrue(marker.first_run)
            baseline = replace(resolve_launch_policy("overnight", "final_gate_only", []), version=2)
            with self.store._connect() as conn:
                self.store._log_approval_policy_in_conn(conn, parent, baseline)
            self.assertEqual(self.store.unattended_snapshot(parent), marker)
            self.assertEqual(engine.effective_approval_policy(parent), baseline)
            config.write_text(base + "[limits]\nmax_invocations = 1", encoding="utf-8")
            engine = OrchestrationEngine(repo, HotReloadConfig(config), StateStore(self.store.db_path))
            for _ in range(2):
                self.store.set_run_result_sha(parent, self.store.get_run(parent)["start_sha"])
                child = engine.create_run(self.rfc, parent_run_id=parent)
                inherited = self.store.unattended_snapshot(child)
                self.assertFalse(inherited.first_run)
                self.assertFalse(inherited.confirm_node_budget)
                self.assertEqual(inherited.metering_version, marker.metering_version)
                self.assertEqual(self.rework_metering(child), 2)
                self.assertEqual(inherited.limits, marker.limits)
                self.assertEqual(inherited.approval_policy.gates, baseline.gates)
                self.assertEqual(inherited.approval_policy, self.store.inherited_approval_policy(parent))
                parent = child
                chain.append(child)
        with self.store._connect() as conn:  # a run v1.4.0 launched keeps its count, and so do its revisions
            conn.execute("UPDATE events SET payload_json='{\"repair_contract\": 1}' WHERE run_id=? AND kind='run_created'", (child,))
        self.store.set_run_result_sha(child, self.store.get_run(child)["start_sha"])
        child = engine.create_run(self.rfc, parent_run_id=child)
        chain.append(child)
        self.assertEqual(self.rework_metering(child), 1)
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = self.store.get_run_lineage_chain(child, conn=conn)
            self.assertEqual([row["id"] for row in rows], chain)
            self.assertTrue(conn.in_transaction)
        self.store.pause_run(child)
        with patch.object(engine, "_ensure_plan", return_value=deskpilot_plan()):
            self.assertEqual(asyncio.run(engine.resume_run(child)), RunStatus.WAITING_HUMAN)
        self.assertEqual(self.store.list_open_decisions(child)[0]["decision_kind"], "plan_signoff")
        events = self.store.get_events(child, limit=-1)
        self.assertNotIn("limits_in_force", [e["kind"] for e in events])
        stale = {"id": 999, "kind": "limits_in_force", "payload_json": '{"max_invocations":1}'}
        self.assertFalse(compute_run_limit_state([*events, stale])["had_limits_event"])

    def rework_metering(self, run_id: str) -> int:
        created = next(e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == "run_created")
        return json.loads(created["payload_json"])["rework_metering"]

    def test_scripted_cli_enables_diagnosis_without_editing_config(self) -> None:
        result = record("enabled")
        self.assertEqual(result["steps"][0]["auto_apply"], 1)
        self.assertEqual([e["run_id"] for e in result["events"] if e["kind"] == SNAPSHOT_EVENT],
                         ["root", "revision"])


class ExplicitConfigTests(test_web_server.WebServerTestCase):
    def _create_server(self):
        self.enterContext(all_ready_host())
        self.enterContext(patch("vibebaton.studio_settings.cli_scan_max_age_sec", return_value=0))
        self.explicit = self.repo / "studio.toml"
        self.explicit.write_bytes(self.config_path.read_bytes())
        return test_web_server.create_server(
            self.repo, port=0, config_path=self.explicit, daemon_spawner=self.fake_spawner,
            credentials_path=self.credentials_path, assistant_config_path=self.assistant_config_path,
            provider_probe=self.provider_probe,
        )

    def test_non_git_explicit_config_and_replay(self):
        base = self.explicit.read_text(encoding="utf-8")
        store = self.server.store
        for i, local in enumerate(("false", "true", None)):
            with self.subTest(local=local):
                enabled = local != "true"
                if local is None:
                    self.config_path.unlink()
                else:
                    self.config_path.write_text(f"[unattended]\nenabled = {local}", encoding="utf-8")
                self.explicit.write_text(base + f"\n[unattended]\nenabled = {str(enabled).lower()}", encoding="utf-8")
                self.server.loader.reload(force=True)
                body = {"mode": "interactive", "rfc_markdown": "# Test", "launch_request_id": f"studio-{i}"}
                status, _, result = self.send_json("/api/runs/start", body)
                self.assertEqual(status, 201, result)
                rid = result["run_id"]
                status, _, replay = self.send_json("/api/runs/start", body)
                self.assertEqual((status, replay["run_id"], replay["reused"]), (200, rid, True))
                self.assertEqual(self.spawn_calls[i:], [(self.repo, self.explicit, rid)])
                store.update_run_status(rid, RunStatus.FAILED)
                events = store.get_events(rid, limit=-1)
                self.assertEqual(sum(e["kind"] == SNAPSHOT_EVENT for e in events), int(enabled))
                marker = store.unattended_snapshot(rid)
                policy = store.effective_approval_policy(rid)
                self.assertEqual(policy.preset, "smart_guard" if enabled else "step_by_step")
                if enabled:
                    self.assertEqual(marker.approval_policy, policy)
                    self.assertTrue(marker.auto_apply)
                else:
                    self.assertIsNone(marker)
                    self.assertFalse(self.server.loader.current.diagnosis.auto_apply)


class SnapshotReplayTests(_ApprovalPolicyWebCase):
    def test_launch_request_replay_after_switch_off(self) -> None:
        self.enterContext(all_ready_host())
        self.enterContext(patch("vibebaton.studio_settings.cli_scan_max_age_sec", return_value=0))
        base = self.config_path.read_text(encoding="utf-8")
        self.config_path.write_text(base + "[unattended]\nenabled = true", encoding="utf-8")
        self.server.loader.reload(force=True)
        rid = self.start_run(launch_request_id="first-launch")
        self.assertTrue(self.store.unattended_snapshot(rid).first_run)
        original = self.store.get_events(rid, limit=-1)
        self.config_path.write_text(base, encoding="utf-8")
        self.server.loader.reload(force=True)
        status, _, reply = self.send_json("/api/runs/start", {"launch_request_id": "first-launch"})
        self.assertEqual((status, reply["run_id"], reply["reused"]), (200, rid, True))
        self.assertEqual(self.store.get_events(rid, limit=-1), original)
        self.assertEqual(len(self.spawn_calls), 1)

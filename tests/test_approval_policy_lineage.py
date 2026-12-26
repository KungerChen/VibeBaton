"""Golden examples for approval policy snapshots across stop-and-replan.

Work record 20261204-214716-m1-t05-approval-policy-lineage (PST).
M1-T05 used baton/26e68a/m1-t05 from base 0755dd4. The store snapshots the
parent baseline in the child creation transaction. The engine supplies the
regular launch default for parents without a baseline. The Web API returns
the preview and the selected policy, which is mirrored in the launch event.

The engine regression reproduced a child with zero policy events before
the fix. The specified unittest command passed all 30 tests with PYTHONPATH
pointing to this worktree. The approval policy, Guided lineage API, lineage
end-to-end, rollback and stdlib suites passed another 58 tests.
Self-tested, pending Studio acceptance. The rollback base is commit 0755dd4.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.approval_policy_fixtures import events_of_kind, make_repo_with_policy
from tests.readiness_fixtures import all_ready_host
from tests.test_web_server import WebServerTestCase, _fake_provider_probe
from vibebaton.approval_policy import APPROVAL_PRESETS, ApprovalPolicy
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import create_server

_UPDATE_EVENT = "approval_policy_updated"
_SMART_GUARD = APPROVAL_PRESETS["smart_guard"]
_FINAL_ONLY = APPROVAL_PRESETS["final_gate_only"]
_PROJECT_DEFAULT = ApprovalPolicy(_SMART_GUARD, "smart_guard", 1, "run_baseline", "project_default")
_SWITCHED = ApprovalPolicy(_FINAL_ONLY, "final_gate_only", 2, "run_baseline", "explicit")
_INHERITED = ApprovalPolicy(_FINAL_ONLY, "final_gate_only", 1, "run_baseline", "lineage_inherited")
# Use a distinct valid gate set so accidentally inheriting the synthetic event fails the test.
_EPHEMERAL = ApprovalPolicy(("milestone_signoff", "final_merge"), "custom", 3, "run_ephemeral", "policy")


def _assert_initial_policy(
    case: unittest.TestCase, store: StateStore, run_id: str, expected: ApprovalPolicy,
) -> None:
    events = events_of_kind(store, run_id, _UPDATE_EVENT)
    case.assertEqual(len(events), 1, events)
    case.assertEqual(events[0]["payload"], expected.to_dict())
    case.assertEqual(events[0]["actor"], "human" if expected.source == "explicit" else "engine")
    case.assertEqual(store.effective_approval_policy(run_id), expected)


class ApprovalPolicyLineageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = make_repo_with_policy(tmp, _SMART_GUARD).resolve()
        baton = repo / ".baton"
        self.rfc = baton / "00_RFC.md"
        self.store = StateStore(baton / "state.sqlite")
        self.engine = OrchestrationEngine(repo, HotReloadConfig(baton / "baton.toml"), self.store)
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))

    def test_replan_inherits_the_latest_baseline_without_parent_decisions(self) -> None:
        parent = self.engine.create_run(self.rfc, approval_policy=_PROJECT_DEFAULT)
        self.store.log_event(parent, _UPDATE_EVENT, actor="human", payload=_SWITCHED.to_dict())
        task = TaskSpec("T1", "Parent task")
        self.store.register_plan(parent, PlanDAG(
            rfc_version="v1", complexity_tier="S",
            milestones=[MilestoneSpec(id="M1", title="Work", tasks=[task])],
        ))
        self.store.update_task(parent, task.id, status=TaskStatus.WAITING_HUMAN)
        self.store.update_run_status(parent, RunStatus.WAITING_HUMAN)
        decision_id = "parent-only-decision"
        self.store.log_event(parent, "waiting_human", task_id=task.id, payload={"decision_id": decision_id})
        self.store.record_human_decision(parent, "approve", note="Allow the parent task", task_id=task.id)
        self.store.log_event(parent, _UPDATE_EVENT, payload=_EPHEMERAL.to_dict())
        self.store.log_event(parent, "auto_approved", task_id=task.id, payload={"decision_id": decision_id})
        self.store.update_run_status(parent, RunStatus.PAUSED)

        self.assertEqual(self.store.effective_approval_policy(parent), _EPHEMERAL)
        self.assertEqual(len(events_of_kind(self.store, parent, "human_decision")), 1)
        context = asyncio.run(self.engine.stop_run_for_replan(parent))
        child = self.engine.create_run(self.rfc, parent_run_id=parent)

        _assert_initial_policy(self, self.store, child, _INHERITED)
        self.assertEqual(self.engine.effective_approval_policy(child), _INHERITED)
        child_row = self.store.get_run(child)
        self.assertEqual((child_row["parent_run_id"], child_row["start_sha"]), (parent, context["current_sha"]))
        self.assertIsNone(child_row["human_decision"])
        self.assertEqual(self.store.get_tasks(child), [])
        for kind in ("waiting_human", "human_decision", "auto_approved"):
            self.assertEqual(events_of_kind(self.store, child, kind), [])
        self.assertNotIn(decision_id, json.dumps(self.store.get_events(child, limit=-1)))
        self.assertEqual(json.loads(self.store.get_run(parent)["human_decision"])["decision"], "approve")
        self.assertEqual(self.store.effective_approval_policy(parent), _EPHEMERAL)

    def test_replan_without_a_parent_baseline_uses_the_launch_default(self) -> None:
        parent = self.engine.create_run(self.rfc)
        self.store.log_event(parent, _UPDATE_EVENT, payload=_EPHEMERAL.to_dict())
        self.assertIsNone(self.store.latest_baseline_approval_policy(parent))
        asyncio.run(self.engine.stop_run_for_replan(parent))

        child = self.engine.create_run(self.rfc, parent_run_id=parent)

        _assert_initial_policy(self, self.store, child, _PROJECT_DEFAULT)
        self.assertIsNone(self.store.latest_baseline_approval_policy(parent))


class ApprovalPolicyReplanWebTests(WebServerTestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_repo_with_policy(tmp, _SMART_GUARD).resolve()
        # Requests send the Vite dev origin, which the server trusts only when listed here.
        self.enterContext(patch.dict(os.environ, {"VIBEBATON_DEV_ORIGINS": self.DEV_ORIGIN}))
        self.enterContext(all_ready_host())
        self.spawn_calls: list[tuple[Path, Path, str]] = []
        self.server = create_server(
            self.repo, port=0, daemon_spawner=self.fake_spawner,
            credentials_path=tmp / "credentials.json", provider_probe=_fake_provider_probe,
        )
        self.store = self.server.store
        self.base = self.start_server(self.server)

    def start_parent(self) -> str:
        status, _, result = self.send_json("/api/runs/start", {"rfc_path": ".baton/00_RFC.md"})
        self.assertEqual(status, 201, result)
        parent = result["run_id"]
        self.store.log_event(parent, _UPDATE_EVENT, actor="human", payload=_SWITCHED.to_dict())
        self.store.log_event(parent, _UPDATE_EVENT, payload=_EPHEMERAL.to_dict())
        return parent

    def assert_launched_policy(self, result: dict[str, Any], expected: ApprovalPolicy) -> None:
        self.assertEqual(result["approval_policy"], expected.to_dict())
        child = result["revision_run_id"]
        self.assertIsInstance(child, str)
        _assert_initial_policy(self, self.store, child, expected)
        (selection,) = events_of_kind(self.store, child, "guided_launch_selection")
        self.assertEqual(selection["payload"]["approval_policy"],
                         {"gates": list(expected.gates), "preset": expected.preset})

    def test_stop_previews_inherited_baseline_and_revision_launch_returns_it(self) -> None:
        parent = self.start_parent()
        status, _, preview = self.send_json(f"/api/runs/{parent}/stop-and-replan", {})
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview.get("approval_policy"), _INHERITED.to_dict())
        self.assertEqual(len(self.spawn_calls), 1)

        status, _, result = self.send_json(f"/api/runs/{parent}/request-changes", {"note": "Replan the task."})

        self.assertEqual(status, 200, result)
        self.assert_launched_policy(result, _INHERITED)

    def test_revision_launch_validates_and_uses_an_explicit_override(self) -> None:
        parent = self.start_parent()
        status, _, result = self.send_json(f"/api/runs/{parent}/stop-and-replan", {})
        self.assertEqual(status, 200, result)
        path = f"/api/runs/{parent}/request-changes"
        note = {"note": "Replan with a task scope gate."}
        for invalid in (None, ["task_scope_amendment"]):
            with self.subTest(invalid=invalid):
                status, _, result = self.send_json(path, {**note, "approval_policy": invalid})
                self.assertEqual(status, 400, result)
                self.assertEqual(len(self.store.list_runs()), 1)
                self.assertEqual(len(self.spawn_calls), 1)

        status, _, result = self.send_json(path, {
            **note, "approval_policy": ["final_merge", "task_scope_amendment", "final_merge"],
        })

        self.assertEqual(status, 200, result)
        expected = ApprovalPolicy(("task_scope_amendment", "final_merge"), "custom", 1, "run_baseline", "explicit")
        self.assert_launched_policy(result, expected)
        self.assertEqual(self.store.latest_baseline_approval_policy(parent), _SWITCHED)


if __name__ == "__main__":
    unittest.main()

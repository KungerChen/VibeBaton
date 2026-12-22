"""Web launch and engine examples for run-scoped approval policy snapshots."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import events_of_kind, make_repo_with_policy, stub_executor, stub_reviewer
from tests.test_guided_api import _git
from tests.test_web_server import WebServerTestCase, _fake_provider_probe
from vibebaton.approval_policy import ALLOWED_APPROVAL_GATES, APPROVAL_PRESETS, ApprovalPolicy
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, PanelMemberConfig, PanelSettings
from vibebaton.engine import OrchestrationEngine
from vibebaton.panel import panel_plan
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import _CanvasRequestHandler, create_server
from vibebaton.workflow_recommend import ProviderReadiness, ReadinessSnapshot, WorkflowLineup

_RUN_START = "/api/runs/start"
_CONFIG_ROLES = "/api/config/roles"
_UPDATE_EVENT = "approval_policy_updated"
_LEGACY_GATES = ("rfc_signoff", "plan_amendment", "final_merge")
_MIGRATED_GATES = ("task_scope_amendment", "milestone_amendment", "final_merge")
_SMART_GUARD = APPROVAL_PRESETS["smart_guard"]
_FINAL_ONLY = APPROVAL_PRESETS["final_gate_only"]
_INVALID_POLICIES = (
    ("unknown", "Unknown approval preset"),
    (["unknown_gate", "final_merge"], "unknown_gate"),
    (["final_merge", 7], "list of strings"),
    (["milestone_amendment"], "final_merge is mandatory"),
    ("full_auto", "final_merge is mandatory"),
    (None, "approval_policy"),
    (False, "approval_policy"),
    ({"gates": ["final_merge"]}, "approval_policy"),
)


class _ApprovalPolicyWebCase(WebServerTestCase):
    def setUp(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_repo_with_policy(tmp, None).resolve()
        # Requests send the Vite dev origin, which the server trusts only when listed here.
        self.enterContext(patch.dict(os.environ, {"VIBEBATON_DEV_ORIGINS": self.DEV_ORIGIN}))
        self.config_path = self.repo / ".baton" / "baton.toml"
        self.spawn_calls: list[tuple[Path, Path, str]] = []
        self.server = create_server(
            self.repo, port=0, daemon_spawner=self.fake_spawner,
            credentials_path=tmp / "credentials.json", provider_probe=_fake_provider_probe,
        )
        self.store = self.server.store
        self.base = self.start_server(self.server)

    def start_run(self, **options: object) -> str:
        status, _, result = self.send_json(_RUN_START, {"rfc_path": ".baton/00_RFC.md", **options})
        self.assertEqual(status, 201, result)
        return result["run_id"]

    def assert_snapshot(self, run_id: str, gates: tuple[str, ...], preset: str, source: str) -> None:
        policy = ApprovalPolicy(gates, preset, 1, "run_baseline", source)
        (event,) = events_of_kind(self.store, run_id, _UPDATE_EVENT)
        self.assertEqual(event["actor"], "human" if source == "explicit" else "engine")
        self.assertEqual(event["payload"], policy.to_dict())
        self.assertEqual(self.store.effective_approval_policy(run_id), policy)

    def replace_project_gates(self, gates: tuple[str, ...], *, before: tuple[str, ...] | None = None) -> None:
        stamp = self.config_path.stat()
        original = self.config_path.read_text(encoding="utf-8")
        header = "[policies]\n"
        previous = header if before is None else f"{header}require_human_approval_at = {json.dumps(before)}\n"
        self.assertIn(previous, original)
        self.config_path.write_text(
            original.replace(previous, f"{header}require_human_approval_at = {json.dumps(gates)}\n", 1),
            encoding="utf-8",
        )
        os.utime(self.config_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))


class ApprovalPolicyLaunchTests(_ApprovalPolicyWebCase):
    def test_launch_modes_snapshot_omitted_explicit_and_legacy_project_policies(self) -> None:
        roles = self.server.loader.current.roles
        lineup: WorkflowLineup = {
            "roles": {role: "stub" for role in roles},
            "model_overrides": {role: "stub:fixture" for role in roles},
        }
        panel = panel_plan(PanelSettings(
            enabled=True, synthesizer_provider="stub", synthesizer_model="fixture",
            members=[PanelMemberConfig("spec", "Correctness", "stub", "fixture")],
        ), "custom", None)
        readiness = ReadinessSnapshot(
            (ProviderReadiness("stub", "cli", True, True),),
            panelist_providers=("stub",), synthesizer_provider="stub", panel_plan=panel,
        )
        cases = (
            ("omitted", {}, _SMART_GUARD, "smart_guard"),
            ("legacy", {}, _MIGRATED_GATES, "custom"),
            ("explicit preset", {"approval_policy": "final_gate_only"}, _FINAL_ONLY, "final_gate_only"),
            ("explicit gates", {"approval_policy": ["final_merge", "milestone_signoff", "final_merge"]},
             ("milestone_signoff", "final_merge"), "custom"),
        )
        with patch.object(_CanvasRequestHandler, "_readiness", return_value=readiness):
            for case, options, expected_gates, expected_preset in cases:
                if case == "legacy":
                    self.replace_project_gates(_LEGACY_GATES)
                for mode in ("interactive", "overnight", "panel"):
                    with self.subTest(case=case, mode=mode):
                        run_id = self.start_run(mode=mode, lineup=lineup, preset="starter_2tier", **options)
                        if options:
                            gates, preset, source = expected_gates, expected_preset, "explicit"
                        elif mode == "interactive":
                            gates, preset, source = ALLOWED_APPROVAL_GATES, "step_by_step", "legacy_interactive"
                        else:
                            gates, preset, source = expected_gates, expected_preset, "project_default"
                        self.assert_snapshot(run_id, gates, preset, source)
                        (selection,) = events_of_kind(self.store, run_id, "guided_launch_selection")
                        expected_selection: dict[str, object] = {
                            "subscription_only": False,
                            "lineup": lineup, "preset": "starter_2tier",
                            "approval_policy": {"gates": list(gates), "preset": preset},
                        }
                        if mode == "panel":
                            expected_selection["panel"] = panel
                        # A lineup launch without a repair confirmation saves the server's fixed-effort baseline.
                        payload = dict(selection["payload"])
                        self.assertIs(payload.pop("allow_repair_effort_step_up"), False)
                        self.assertIs(payload.pop("repair_snapshot")["allow_repair_effort_step_up"], False)
                        self.assertEqual(payload, expected_selection)
                        self.store.update_run_status(run_id, RunStatus.COMPLETED)

    def test_invalid_policy_leaves_no_run_branch_or_dispatch(self) -> None:
        for raw, message in _INVALID_POLICIES:
            with self.subTest(approval_policy=raw):
                status, _, body = self.send_json(_RUN_START, {"rfc_markdown": "# RFC", "approval_policy": raw})
                self.assertEqual(status, 400, body)
                self.assertIn(message, body["error"])
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.spawn_calls, [])
        self.assertEqual(_git(self.repo, "branch", "--format=%(refname:short)"), "main")
        self.assertFalse((self.repo / ".baton" / "ui_rfcs").exists())

    def test_replay_leaves_the_run_and_policy_event_untouched(self) -> None:
        key = "approval-launch"
        run_id = self.start_run(launch_request_id=key, approval_policy="smart_guard")
        original_run = self.store.get_run(run_id)
        original_events = self.store.get_events(run_id, limit=-1)
        self.replace_project_gates(ALLOWED_APPROVAL_GATES)
        status, _, reply = self.send_json(_RUN_START, {
            "launch_request_id": key, "mode": "interactive", "approval_policy": "final_gate_only",
        })
        self.assertEqual((status, reply["run_id"], reply["reused"]), (200, run_id, True))
        self.assertEqual(self.store.list_runs(), [original_run])
        self.assertEqual(self.store.get_events(run_id, limit=-1), original_events)
        self.assertEqual(len(self.spawn_calls), 1)
        self.assert_snapshot(run_id, _SMART_GUARD, "smart_guard", "explicit")

    def test_launch_rolls_back_when_the_selection_event_cannot_be_written(self) -> None:
        with self.store._connect() as conn:
            conn.execute("""
                CREATE TRIGGER reject_selection BEFORE INSERT ON events
                WHEN NEW.kind = 'guided_launch_selection'
                BEGIN SELECT RAISE(ABORT, 'fixture could not save the launch selection'); END
            """)
        status, _, body = self.send_json(_RUN_START, {"rfc_markdown": "# RFC", "launch_request_id": "rollback"})
        self.assertEqual((status, body["code"]), (409, "LAUNCH_FAILED"))
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.spawn_calls, [])
        self.assertEqual(_git(self.repo, "branch", "--format=%(refname:short)"), "main")
        self.assertEqual(list((self.repo / ".baton" / "ui_rfcs").iterdir()), [])
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM events").fetchone()[0], 0)


class ApprovalPolicyConfigTests(_ApprovalPolicyWebCase):
    def test_roles_reads_and_writes_the_normalized_policy(self) -> None:
        status, _, initial = self.get(_CONFIG_ROLES)
        self.assertEqual(status, 200, initial)
        self.assertEqual(initial["policies"]["approval_policy"], {"gates": list(_SMART_GUARD), "preset": "smart_guard"})

        # A formatted legacy array on disk must be replaced as a whole.
        original = self.config_path.read_text(encoding="utf-8").replace(
            "[policies]\n", '["policies"]\n"require_human_approval_at" = [\n'
            '  "rfc_signoff", "plan_amendment", # ]\n  "final_merge",\n] # keep this comment\n',
        )
        self.config_path.write_bytes(original.replace("\n", "\r\n").encode("utf-8"))
        for raw, gates, preset in (
            ("step_by_step", ALLOWED_APPROVAL_GATES, "step_by_step"),
            (list(reversed(_LEGACY_GATES)) + ["final_merge"], _MIGRATED_GATES, "custom"),
        ):
            with self.subTest(approval_policy=raw):
                expected = tomllib.loads(original)
                expected["policies"]["require_human_approval_at"] = list(gates)
                expected_policy = {"approval_policy": {"gates": list(gates), "preset": preset}}
                status, _, body = self.send_json(_CONFIG_ROLES, {"policies": {"approval_policy": raw}})
                self.assertEqual(status, 200, body)
                self.assertEqual(body["policies"]["approval_policy"], expected_policy["approval_policy"])
                contents = self.config_path.read_bytes()
                self.assertEqual(tomllib.loads(contents.decode("utf-8")), expected)
                expected_line = f'"require_human_approval_at" = {json.dumps(gates)} # keep this comment\r\n'
                self.assertIn(expected_line.encode("utf-8"), contents)
                self.assertEqual(self.get(_CONFIG_ROLES)[2]["policies"]["approval_policy"], expected_policy["approval_policy"])

    def test_roles_rejects_invalid_policy_without_writing_config(self) -> None:
        original = self.config_path.read_bytes()
        for raw, message in _INVALID_POLICIES:
            with self.subTest(approval_policy=raw):
                status, _, body = self.send_json(_CONFIG_ROLES, {"policies": {"approval_policy": raw}})
                self.assertEqual(status, 400, body)
                self.assertIn(message, body["error"])
                self.assertEqual(self.config_path.read_bytes(), original)


class ApprovalPolicyEngineTests(_ApprovalPolicyWebCase):
    def use_verified_plan(
        self, run_id: str, *, dependent_task: TaskSpec | None = None, integration_gate: str | None = None,
    ) -> None:
        command = f'"{sys.executable}" -c "from pathlib import Path; assert Path(\'out/check.txt\').is_file()"'
        tasks = [TaskSpec(
            "T1", "Write the output", verify_cmd=command,
            allowed_paths=["out/check.txt"], acceptance_criteria=["The output exists."],
        )]
        if dependent_task is not None:
            tasks.append(dependent_task)
        plan = PlanDAG("v1.0", "M", [MilestoneSpec(
            "M1", "Verify the output", gate_commands=[integration_gate or command], tasks=tasks,
        )])
        # This scripted policy runner supplies original amendment verdicts and deferral rounds.
        fx.legacy_sample(self.store, run_id)
        path = self.repo / ".baton" / "test-plan.json"
        path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        self.store.update_run_status(run_id, RunStatus.PENDING, plan_path=str(path))

    def test_legacy_first_read_records_one_baseline_even_with_concurrent_readers(self) -> None:
        self.replace_project_gates(_LEGACY_GATES)
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        run_id = engine.create_run(self.repo / ".baton" / "00_RFC.md", mode="interactive")
        self.assertIsNone(self.store.effective_approval_policy(run_id))

        observed = self.store.effective_approval_policy
        all_read = threading.Barrier(4, timeout=5)

        def read_before_initializing(run_id: str) -> ApprovalPolicy | None:
            policy = observed(run_id)
            all_read.wait()
            return policy

        with patch.object(self.store, "effective_approval_policy", side_effect=read_before_initializing):
            with ThreadPoolExecutor(max_workers=4) as pool:
                policies = list(pool.map(engine.effective_approval_policy, [run_id] * 4))

        self.replace_project_gates(ALLOWED_APPROVAL_GATES, before=_LEGACY_GATES)
        self.assertEqual(engine.cfg.policies.require_human_approval_at, list(ALLOWED_APPROVAL_GATES))
        self.assertEqual(policies, [engine.effective_approval_policy(run_id)] * 4)
        self.assert_snapshot(run_id, _MIGRATED_GATES, "custom", "project_default")

    def assert_task_amendment_waits_for_human(
        self, run_id: str, *policy_reviews: dict[str, object],
    ) -> AsyncMock:
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        reason = "The output needs a shared adapter outside the task's allowed_paths."
        task_review = stub_reviewer({"verdict": "PLAN_AMENDMENT", "summary": reason}, *policy_reviews)
        roles = {
            "bulk_worker": stub_executor({"out/check.txt": "checked\n"}),
            "critical_executor": stub_executor({"out/consumer.txt": "consumed\n"}),
            "micro_orchestrator": task_review,
            "milestone_reviewer": stub_reviewer({"verdict": "PASS"}),
        }

        async def invoke(*, role_name: str, **kwargs: Any) -> tuple[CLIResult, str]:
            return await roles[role_name](**kwargs)

        with patch.object(engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(asyncio.run(engine.execute_run(run_id)), RunStatus.WAITING_HUMAN)

        roles["critical_executor"].assert_not_awaited()
        roles["milestone_reviewer"].assert_not_awaited()
        run = self.store.get_run(run_id)
        task = self.store.get_task(run_id, "T1")
        self.assertEqual(run["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(task["status"], TaskStatus.WAITING_HUMAN)
        self.assertIn(reason, run["human_prompt"])
        (receipt,) = events_of_kind(self.store, run_id, "gate_receipt")
        self.assertEqual((receipt["task_id"], receipt["payload"]["exit_code"]), ("T1", 0))
        (amendment,) = events_of_kind(self.store, run_id, "plan_amendment_requested")
        self.assertEqual((amendment["milestone_id"], amendment["task_id"]), ("M1", "T1"))
        self.assertEqual(amendment["payload"]["decision_kind"], "task_scope_amendment")
        self.assertIn(reason, amendment["message"])
        self.assertEqual(events_of_kind(self.store, run_id, "task_review_passed"), [])
        self.assertEqual(events_of_kind(self.store, run_id, "scope_deferred"), [])
        (milestone,) = self.store.get_milestones(run_id)
        self.assertEqual(_git(self.repo, "rev-parse", milestone["branch_name"]), run["start_sha"])
        return task_review

    def test_smart_guard_waits_for_human_before_dispatching_dependent_task(self) -> None:
        run_id = self.start_run()
        self.use_verified_plan(run_id, dependent_task=TaskSpec(
            "T2", "Consume the output", assignee_role="critical_executor", reviewer_role=None,
            depends_on=["T1"], allowed_paths=["out/consumer.txt"],
        ))

        self.assert_snapshot(run_id, _SMART_GUARD, "smart_guard", "project_default")
        task_review = self.assert_task_amendment_waits_for_human(run_id)
        task_review.assert_awaited_once()
        task = self.store.get_task(run_id, "T1")
        self.assertEqual(json.loads(task["last_review_json"])["verdict"], "PLAN_AMENDMENT")
        self.assertEqual(events_of_kind(self.store, run_id, "task_scope_review_requested"), [])
        self.assertEqual(self.store.get_task(run_id, "T2")["status"], TaskStatus.PENDING)

    def test_final_gate_only_waits_when_leaf_policy_review_lacks_deferral_evidence(self) -> None:
        run_id = self.start_run(approval_policy="final_gate_only")
        self.use_verified_plan(run_id)

        self.assert_snapshot(run_id, _FINAL_ONLY, "final_gate_only", "explicit")
        task_review = self.assert_task_amendment_waits_for_human(run_id, {"verdict": "PASS"})
        first, second = (call.kwargs["prompt"] for call in task_review.await_args_list)
        (policy,) = events_of_kind(self.store, run_id, _UPDATE_EVENT)
        self.assertNotIn("project approval policy", first)
        self.assertIn(f"project approval policy v1 (policy_event_id={policy['id']}", second)
        self.assertNotIn("human project owner", second.casefold())
        self.assertIn("did not establish an explicit cross-path deferral", self.store.get_run(run_id)["human_prompt"])

    def test_final_gate_only_closes_a_verified_leaf_deferral_before_final_merge(self) -> None:
        self.replace_project_gates(ALLOWED_APPROVAL_GATES)
        run_id = self.start_run(approval_policy="final_gate_only")
        integration_gate = (
            f'"{sys.executable}" -B -c "from shared.adapter import read_output; '
            'assert read_output() == \'checked\'"'
        )
        self.use_verified_plan(run_id, integration_gate=integration_gate)
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        item = {
            "criterion_ref": "The output exists.",
            "missing_behavior": "Read the task output through the shared adapter for milestone verification.",
            "suggested_paths": ["shared/adapter.py"],
            "verification_hint": "Call read_output() and assert that it returns checked.",
        }
        task_review = stub_reviewer(
            {"verdict": "PLAN_AMENDMENT", "summary": item["missing_behavior"]},
            {"verdict": "PASS", "deferred_items": [item]},
        )
        integration = stub_executor({
            "shared/adapter.py": "from pathlib import Path\n\n"
            "def read_output():\n"
            "    return Path('out/check.txt').read_text().strip()\n",
        })
        roles = {
            "bulk_worker": stub_executor({"out/check.txt": "checked\n"}),
            "critical_executor": integration,
            "micro_orchestrator": task_review,
        }

        async def invoke(*, role_name: str, **kwargs: Any) -> tuple[CLIResult, str]:
            if role_name == "milestone_reviewer":
                (open_deferral,) = self.store.open_scope_deferrals(run_id, "M1")
                deferral_id = open_deferral["deferral_id"]
                self.assertIn(deferral_id, kwargs["prompt"])
                return await stub_reviewer({"verdict": "PASS", "resolved_deferral_ids": [deferral_id]})(**kwargs)
            return await roles[role_name](**kwargs)

        with patch.object(engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(asyncio.run(engine.execute_run(run_id)), RunStatus.READY_FOR_FINAL_GATE)

        self.assert_snapshot(run_id, _FINAL_ONLY, "final_gate_only", "explicit")
        self.assertEqual(task_review.await_count, 2)
        integration.assert_awaited_once()
        (policy,) = events_of_kind(self.store, run_id, _UPDATE_EVENT)
        (task_gate, milestone_gate) = events_of_kind(self.store, run_id, "gate_receipt")
        self.assertEqual((task_gate["payload"]["scope"], task_gate["payload"]["exit_code"]), ("task", 0))
        self.assertEqual((milestone_gate["payload"]["scope"], milestone_gate["payload"]["exit_code"]), ("milestone", 0))
        (scoped_review,) = events_of_kind(self.store, run_id, "task_scope_review_requested")
        self.assertEqual(scoped_review["payload"], {
            "source": "policy", "policy_event_id": policy["id"], "candidate_sha": task_gate["payload"]["candidate_sha"],
        })
        (deferred,) = events_of_kind(self.store, run_id, "scope_deferred")
        self.assertEqual(deferred["actor"], "engine")
        self.assertEqual(deferred["payload"]["items"], [item])
        self.assertEqual(_git(self.repo, "show", "--format=", "--name-only", deferred["payload"]["commit_sha"]), "out/check.txt")
        (resolved,) = events_of_kind(self.store, run_id, "scope_deferred_resolved")
        self.assertEqual(resolved["payload"]["deferral_ids"], [deferred["payload"]["deferral_id"]])
        self.assertLess(milestone_gate["id"], resolved["id"])
        self.assertEqual(self.store.open_scope_deferrals(run_id, "M1"), [])
        self.assertEqual(events_of_kind(self.store, run_id, "human_decision"), [])
        self.assertEqual(events_of_kind(self.store, run_id, "plan_amendment_requested"), [])
        self.assertEqual(engine.finalize_run(run_id)["status"], RunStatus.READY_FOR_FINAL_GATE)

    def test_running_smart_guard_ignores_hot_reload_and_still_requires_final_merge(self) -> None:
        run_id = self.start_run()
        self.use_verified_plan(run_id)
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        executor = stub_executor({"out/check.txt": "checked\n"})
        task_review = stub_reviewer({"verdict": "PASS"})
        milestone_review = stub_reviewer({"verdict": "PASS"})

        async def invoke(*, role_name: str, **kwargs: Any) -> tuple[CLIResult, str]:
            if role_name == "bulk_worker":
                return await executor(**kwargs)
            if role_name == "micro_orchestrator":
                self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.REVIEWING)
                self.replace_project_gates(ALLOWED_APPROVAL_GATES)
                self.assertEqual(engine.cfg.policies.require_human_approval_at, list(ALLOWED_APPROVAL_GATES))
                self.assertEqual(engine.effective_approval_policy(run_id).gates, _SMART_GUARD)
                return await task_review(**kwargs)
            self.assertEqual(role_name, "milestone_reviewer")
            return await milestone_review(**kwargs)

        with patch.object(engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(asyncio.run(engine.execute_run(run_id)), RunStatus.READY_FOR_FINAL_GATE)

        task_review.assert_awaited_once()
        self.assertEqual(executor.await_count, 1)
        self.assertEqual(self.store.get_task(run_id, "T1")["status"], TaskStatus.PASSED)
        self.assertEqual(events_of_kind(self.store, run_id, "plan_amendment_requested"), [])
        self.assertEqual(events_of_kind(self.store, run_id, "human_decision"), [])
        self.assert_snapshot(run_id, _SMART_GUARD, "smart_guard", "project_default")
        self.assertEqual(engine.finalize_run(run_id)["status"], RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), self.store.get_run(run_id)["start_sha"])

    def test_final_gate_only_uses_milestone_remediation_with_full_project_gates(self) -> None:
        self.replace_project_gates(ALLOWED_APPROVAL_GATES)
        run_id = self.start_run(approval_policy="final_gate_only")
        self.use_verified_plan(run_id)
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)
        remediate = stub_executor({"out/check.txt": "checked again\n"})
        review_milestone = stub_reviewer({"verdict": "PLAN_AMENDMENT"}, {"verdict": "PASS"})
        roles = {
            "bulk_worker": stub_executor({"out/check.txt": "checked\n"}),
            "critical_executor": remediate,
            "micro_orchestrator": stub_reviewer({"verdict": "PASS"}),
            "milestone_reviewer": review_milestone,
        }

        async def invoke(*, role_name: str, **kwargs: Any) -> tuple[CLIResult, str]:
            return await roles[role_name](**kwargs)

        with patch.object(engine, "_invoke_role", side_effect=invoke):
            self.assertEqual(asyncio.run(engine.execute_run(run_id)), RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(remediate.await_count, 1)
        self.assertEqual(review_milestone.await_count, 2)
        self.assertEqual(len(events_of_kind(self.store, run_id, "milestone_fix_applied")), 1)
        self.assert_snapshot(run_id, _FINAL_ONLY, "final_gate_only", "explicit")


if __name__ == "__main__":
    unittest.main()

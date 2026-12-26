"""HTTP acceptance examples for concurrent approvals and policy switches (RFC 10–11)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import (
    DESKPILOT_CASE,
    deskpilot_plan,
    events_of_kind,
    make_deskpilot_repo,
    stub_executor,
)
from tests.test_web_server import WebServerTestCase
from vibebaton.approval_policy import ALLOWED_APPROVAL_GATES, resolve_launch_policy
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import DecisionKind, ResolveDecisionResult, RunDecision, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.review_repair import ApprovalPurpose, NodeKey
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import _set_toml_table_literals, create_server

_A, _B, _C = "M1-T01", "M1-T06", "M1-T03"
_DECISION_FIELDS = ("decision_id", "decision_kind", "milestone_id", "task_id", "candidate_sha")
_STEP_BY_STEP = resolve_launch_policy("overnight", "step_by_step", ())


def _decision_body(row: RunDecision) -> dict[str, object]:
    return {field: row[field] for field in _DECISION_FIELDS}


class ApprovalPolicyResolveApiTests(WebServerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store: StateStore = self.server.store

    def _seed_run(self) -> str:
        run_id = self.store.create_run(self.repo, self.repo / "RFC.md", approval_policy=_STEP_BY_STEP)
        tasks = [TaskSpec(task_id, f"Task {task_id}") for task_id in (_A, _B, _C)]
        self.store.register_plan(run_id, PlanDAG("v1", "M", [MilestoneSpec("M1", "Approval cases", tasks=tasks)]))
        self.store.update_run_status(run_id, RunStatus.RUNNING)
        return run_id

    def _open(self, run_id: str, task_id: str, kind: DecisionKind = "task_scope_amendment") -> str:
        return self.store.open_decision(run_id, kind, "M1", task_id, "a" * 40)

    def _snapshot(self, run_id: str) -> dict[str, Any]:
        status, _, body = self.get(f"/api/runs/{run_id}")
        self.assertEqual(status, 200, body)
        return body

    def _resolve(self, run_id: str, **fields: object) -> tuple[int, dict[str, Any]]:
        status, _, body = self.send_json(f"/api/runs/{run_id}/resolve", {"decision": "approve", **fields})
        return status, body

    def _policy(self, run_id: str, **fields: object) -> tuple[int, dict[str, Any]]:
        request = {"gates": ["final_merge"], "expected_policy_version": 1, "idempotency_key": "baseline", **fields}
        status, _, body = self.send_json(f"/api/runs/{run_id}/approval-policy", request)
        return status, body

    def _queued_post(self, path, body, while_queued):
        lock = self.server._launch_lock
        waiting = threading.Event()

        @contextmanager
        def guard():
            waiting.set()
            with lock:
                yield

        with ThreadPoolExecutor(1) as pool, patch.object(self.server, "_launch_lock", guard()):
            with lock:
                pending = pool.submit(self.send_json, path, body)
                self.assertTrue(waiting.wait(5))
                while_queued()
            return pending.result(timeout=10)

    def test_queued_answer_never_consumes_a_new_question(self) -> None:
        run = self._seed_run()
        for fields in ({"decision": "approve"}, {"choice": "reject", "task_id": _A},
                       {"decision": "approve", "expected_policy_version": 1, "idempotency_key": "late"}):
            with self.subTest(fields=fields):
                old = self._open(run, _A)

                def replace_question():
                    self.store.resolve_decision(run, "approve", decision_id=old)
                    self._open(run, _A)

                status, _, body = self._queued_post(f"/api/runs/{run}/resolve", fields, replace_question)
                self.assertEqual(status, 409, body)
                current, = self.store.list_open_decisions(run)
                self.assertNotEqual(current["decision_id"], old)
                self.assertEqual(self.store.get_task(run, _A)["status"], "WAITING_HUMAN")
                self.assertFalse(self.spawn_calls)
                self.store.resolve_decision(run, "approve", decision_id=current["decision_id"])

    def test_queued_task_answer_ignores_other_task_changes(self) -> None:
        run = self._seed_run()
        self._open(run, _A)
        sibling = self._open(run, _B)

        def replace_sibling():
            self.store.resolve_decision(run, "approve", decision_id=sibling)
            self._open(run, _B)

        status, _, body = self._queued_post(
            f"/api/runs/{run}/resolve", {"task_id": _A, "choice": "approve"}, replace_sibling)
        self.assertEqual(status, 200, body)
        self.assertEqual([d["task_id"] for d in self.store.list_open_decisions(run)], [_B])
        self.assertEqual(self.store.get_task(run, _A)["status"], "PENDING")
        self.assertFalse(self.spawn_calls)

    def test_queued_resume_cannot_clear_a_later_user_pause(self) -> None:
        run = self._seed_run()
        self.store.pause_run(run, manual_request="Original")
        status, _, body = self._queued_post(
            f"/api/runs/{run}/control", {"action": "resume"}, lambda: self.store.pause_run(run, manual_request="Later"))
        self.assertEqual((status, body.get("code")), (409, "RUN_BUSY"))
        self.assertEqual(self.store.get_run(run)["status"], "PAUSED")
        self.assertFalse(self.spawn_calls)

    def test_queued_answer_expires_on_a_workspace_round_trip(self) -> None:
        from vibebaton.web_server import _switch_workspace_locked

        run = self._seed_run()
        original = self._open(run, _A)
        other = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (other / ".baton").mkdir()
        (other / ".baton/baton.toml").write_bytes(self.config_path.read_bytes())

        def switch_back():
            with self.server.config_lock:
                _switch_workspace_locked(self.server, other)
                _switch_workspace_locked(self.server, self.repo)

        status, _, body = self._queued_post(f"/api/runs/{run}/resolve", {"decision": "approve"}, switch_back)
        self.assertEqual((status, body.get("code")), (409, "WORKSPACE_CHANGED"))
        self.assertEqual([d["decision_id"] for d in self.store.list_open_decisions(run)], [original])
        self.assertFalse(self.spawn_calls)

    def test_same_kind_approval_leaves_a_real_merge_conflict_waiting(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = make_deskpilot_repo(tmp, auto_resolve_merge_conflicts=False)
        config_path = repo / ".baton" / "baton.toml"
        # Both writers must hold a slot while synchronizing their real conflict.
        config = config_path.read_text(encoding="utf-8")
        command = tomllib.loads(config)["providers"]["stub"]["command"]
        if "{model}" not in command:
            command.append("{model}")
        config_path.write_text(_set_toml_table_literals(config, "providers.stub", {
            "command": json.dumps(command), "max_concurrency": "2",
        }), encoding="utf-8")
        server = create_server(repo, port=0, daemon_spawner=self.fake_spawner, credentials_path=self.credentials_path)
        self.store = server.store
        self.base = self.start_server(server)
        engine = OrchestrationEngine(repo, HotReloadConfig(config_path), self.store)
        self.assertFalse(engine.cfg.policies.auto_resolve_merge_conflicts)
        plan = deskpilot_plan()
        first, = plan.milestones[0].tasks
        competing = replace(first, id=_B, title="Add a competing workbook case")
        plan.milestones[0].tasks.extend([
            competing,
            TaskSpec(_A, "First scope amendment", depends_on=[_B]),
            TaskSpec(_C, "Second scope amendment", depends_on=[_B]),
        ])
        plan_path = repo / ".baton" / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        run_id = engine.create_run(repo / ".baton" / "00_RFC.md", plan_path=plan_path, approval_policy=_STEP_BY_STEP)

        async def produce_conflict() -> RunStatus:
            # Both workers fork the same milestone commit. The second merges after the first.
            second_checked_out = asyncio.Event()
            first_merged = asyncio.Event()
            complete_task = self.store.complete_task
            first_worker = stub_executor({DESKPILOT_CASE: '{"worksheet_names": ["Summary"], "calculation_mode": "auto"}'})
            second_worker = stub_executor({DESKPILOT_CASE: '{"worksheet_names": ["Data"], "calculation_mode": "auto"}'})

            def complete(rid: str, milestone_id: str, task_id: str, **kwargs: Any) -> None:
                complete_task(rid, milestone_id, task_id, **kwargs)
                if task_id == first.id:
                    first_merged.set()

            async def invoke(
                provider: object, *, extra_env: dict[str, str], prompt: str, **kwargs: Any,
            ) -> CLIResult:
                role_name = extra_env["VIBEBATON_ROLE"]
                task_id = extra_env["VIBEBATON_TASK_ID"]
                if role_name == "micro_orchestrator":
                    output = fx.pass_review(prompt, "The JSON case passes the gate.")
                    return CLIResult("ok", 0, output, "", 0, ["stub"])
                self.assertEqual(role_name, "bulk_worker")
                if task_id == first.id:
                    await asyncio.wait_for(second_checked_out.wait(), timeout=20)
                    return (await first_worker(**kwargs))[0]
                self.assertEqual(task_id, _B)
                second_checked_out.set()
                await asyncio.wait_for(first_merged.wait(), timeout=20)
                return (await second_worker(**kwargs))[0]

            with patch("vibebaton.engine.run_provider_cli", side_effect=invoke), patch.object(
                self.store, "complete_task", side_effect=complete,
            ):
                return await engine.execute_run(run_id)

        self.assertEqual(asyncio.run(produce_conflict()), RunStatus.WAITING_HUMAN)
        conflict, = self.store.list_open_decisions(run_id)
        self.assertEqual((conflict["decision_kind"], conflict["task_id"]), ("merge_conflict", _B))
        self.assertIsNotNone(conflict["candidate_sha"])
        git_error, = events_of_kind(self.store, run_id, "git_error")
        self.assertIn(DESKPILOT_CASE, git_error["message"])
        selected = self._open(run_id, _A)
        sibling = self._open(run_id, _C)
        waiting = self._snapshot(run_id)
        self.assertEqual(waiting["approval_policy"], {
            "version": 1, "preset": "step_by_step", "gates": list(ALLOWED_APPROVAL_GATES),
        })
        self.assertEqual([row["decision_id"] for row in waiting["open_decisions"]],
                         [conflict["decision_id"], selected, sibling])

        bad_status, bad_body = self._resolve(
            run_id, decision_id=conflict["decision_id"], auto_approve_same_kind=True, expected_policy_version=1,
        )
        self.assertEqual(bad_status, 400, bad_body)
        self.assertIn("auto_approve_same_kind", bad_body["error"])
        self.assertEqual(self._snapshot(run_id)["open_decisions"], waiting["open_decisions"])

        body = {"decision_id": selected, "auto_approve_same_kind": True,
                "expected_policy_version": 1, "idempotency_key": "scope-approval"}
        result = self._resolve(run_id, **body)
        self.assertEqual(result, (200, {"run_id": run_id, "decision": "approve", "daemon_pid": None}))
        after = self._snapshot(run_id)
        tasks = {row["id"]: row["status"] for row in after["tasks"]}
        self.assertEqual((tasks[_A], tasks[_B], tasks[_C]),
                         (TaskStatus.PENDING, TaskStatus.WAITING_HUMAN, TaskStatus.PENDING))
        self.assertEqual(after["run"]["status"], RunStatus.WAITING_HUMAN)
        state = self.store.get_repair_state(NodeKey(run_id, "task", _B))
        self.assertIsNotNone(state)
        self.assertIsNotNone(state.approval)
        self.assertTrue(state.candidate.candidate_id)
        self.assertEqual(state.candidate.candidate_sha, conflict["candidate_sha"])
        self.assertEqual(state.approval.decision_id, conflict["decision_id"])
        self.assertEqual(state.approval.purpose, ApprovalPurpose.CONFLICT)
        self.assertEqual(after["open_decisions"], [{
            **_decision_body(conflict), "purpose": ApprovalPurpose.CONFLICT, "prompt": waiting["open_decisions"][0]["prompt"],
            "cycle": 0, "candidate_id": state.candidate.candidate_id,
        }])
        self.assertEqual(after["approval_policy"], {
            "version": 2, "preset": "custom", "gates": list(ALLOWED_APPROVAL_GATES[1:]),
        })
        self.assertEqual(self.get("/api/runs/latest")[2]["open_decisions"], after["open_decisions"])
        automatic, = events_of_kind(self.store, run_id, "auto_approved")
        self.assertEqual(automatic["payload"]["decision_id"], sibling)
        self.assertEqual(self._resolve(run_id, **body), result)
        self.assertEqual(self.spawn_calls, [])

        resolve_conflict = {"decision_id": conflict["decision_id"], "expected_policy_version": 2,
                            "idempotency_key": "conflict-approval", "note": "Use the integrated workbook case."}
        response = self._resolve(run_id, **resolve_conflict)
        self.assertEqual(response, (200, {"run_id": run_id, "decision": "approve", "daemon_pid": 4242}))
        self.assertEqual(self._resolve(run_id, **resolve_conflict), response)
        self.assertEqual(self.spawn_calls, [(repo, config_path, run_id)])
        resumed = self._snapshot(run_id)
        self.assertEqual(resumed["run"]["status"], RunStatus.RUNNING)
        self.assertEqual(resumed["open_decisions"], [])
        self.assertEqual(self.store.get_task(run_id, _B)["status"], TaskStatus.PENDING)

    def test_two_tabs_and_a_stale_policy_version_return_current_state(self) -> None:
        run_id = self._seed_run()
        chosen = self._open(run_id, _A)
        ready = threading.Barrier(2)

        def submit(key: str) -> tuple[int, dict[str, Any]]:
            ready.wait(timeout=5)
            return self._resolve(run_id, decision_id=chosen, expected_policy_version=1, idempotency_key=key)

        with ThreadPoolExecutor(max_workers=2) as tabs:
            replies = sorted(tabs.map(submit, ("tab-a", "tab-b")), key=lambda reply: reply[0])
        self.assertEqual([status for status, _ in replies], [200, 409])
        _, conflict = replies[1]
        self.assertEqual((conflict["run_status"], conflict["policy_version"], conflict["open_decisions"]),
                         (RunStatus.RUNNING, 1, []))
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])

        newer = self._open(run_id, _A)
        self.assertNotEqual(chosen, newer)
        self.assertEqual(self._policy(run_id)[0], 200)
        latest = self._snapshot(run_id)
        for fields in ({"decision_id": newer, "expected_policy_version": 1},
                       {"decision_id": chosen, "expected_policy_version": 2}):
            with self.subTest(fields=fields):
                status, body = self._resolve(run_id, idempotency_key="stale-tab", **fields)
                self.assertEqual(status, 409, body)
                self.assertEqual(body["policy_version"], 2)
                self.assertEqual(body["approval_policy"], latest["approval_policy"])
                self.assertEqual(body["open_decisions"], latest["open_decisions"])
        self.assertEqual(self._snapshot(run_id)["tasks"], latest["tasks"])
        self.assertEqual(self._snapshot(run_id)["open_decisions"], latest["open_decisions"])
        self.assertEqual(len(events_of_kind(self.store, run_id, "human_decision")), 1)
        self.assertEqual(len(self.spawn_calls), 1)

    def test_switch_only_reports_exempt_decisions_and_explicit_apply_settles_them(self) -> None:
        run_id = self._seed_run()
        scope = self._open(run_id, _A)
        conflict = self._open(run_id, _B, "merge_conflict")
        amendment = self._open(run_id, _C, "milestone_amendment")
        before = self._snapshot(run_id)

        updated = self._policy(run_id, gates=["final_merge", "final_merge"])
        self.assertEqual(updated, (200, {
            "version": 2, "gates": ["final_merge"], "preset": "final_gate_only",
            "open_decisions": before["open_decisions"], "newly_exempt_decision_ids": [scope, amendment],
        }))
        after = self._snapshot(run_id)
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["open_decisions"], before["open_decisions"])
        self.assertEqual(after["run"]["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(events_of_kind(self.store, run_id, "human_decision"), [])
        self.assertEqual(self.spawn_calls, [])
        stale_status, stale = self._policy(run_id, idempotency_key="another-tab")
        self.assertEqual(stale_status, 409, stale)
        self.assertEqual(stale["approval_policy"], after["approval_policy"])
        self.assertEqual(stale["open_decisions"], after["open_decisions"])

        self.assertEqual(self._resolve(run_id, decision_id=conflict, expected_policy_version=2, source="policy_apply")[0], 400)
        for decision_id in (scope, amendment):
            status, body = self._resolve(
                run_id, decision_id=decision_id, expected_policy_version=2,
                idempotency_key=f"apply-{decision_id}", source="policy_apply",
            )
            self.assertEqual(status, 200, body)
            self.assertIsNone(body["daemon_pid"])
        self.assertEqual(self._policy(run_id), updated)
        self.assertEqual(self.spawn_calls, [])
        self.assertEqual([row["decision_id"] for row in self._snapshot(run_id)["open_decisions"]], [conflict])
        _, baseline = events_of_kind(self.store, run_id, "approval_policy_updated")
        applied = events_of_kind(self.store, run_id, "human_decision")
        self.assertEqual([event["actor"] for event in applied], ["engine", "engine"])
        self.assertEqual([event["payload"]["source"] for event in applied], ["policy_apply", "policy_apply"])
        self.assertEqual([event["payload"]["policy_event_id"] for event in applied], [baseline["id"], baseline["id"]])

    def _assert_guarded_approvals(self, run_id: str, status: RunStatus) -> None:
        first = self._open(run_id, _A)
        second = self._open(run_id, _C)
        before = self._snapshot(run_id)
        policy_status, switched = self._policy(run_id)
        self.assertEqual(policy_status, 200, switched)
        self.assertEqual(switched["open_decisions"], before["open_decisions"])
        self.assertEqual(switched["newly_exempt_decision_ids"], [first, second])
        self.assertEqual(self._snapshot(run_id)["tasks"], before["tasks"])
        self.assertEqual(self.spawn_calls, [])

        for decision_id, source in ((first, "human"), (second, "policy_apply")):
            reply, body = self._resolve(run_id, decision_id=decision_id, expected_policy_version=2, source=source)
            self.assertEqual(reply, 200, body)
            self.assertIsNone(body["daemon_pid"])
        after = self._snapshot(run_id)
        self.assertEqual(after["run"]["status"], status)
        self.assertEqual(after["open_decisions"], [])
        self.assertEqual(self.spawn_calls, [])

    def test_manual_pause_guards_approval_and_policy_switch(self) -> None:
        run_id = self._seed_run()
        self.assertEqual(self.send_json(f"/api/runs/{run_id}/control", {"action": "pause"})[0], 200)
        self._assert_guarded_approvals(run_id, RunStatus.PAUSED)

    def test_hard_limit_pause_guards_approval_and_policy_switch(self) -> None:
        run_id = self._seed_run()
        self.store.pause_run(run_id, summary="Run limit reached")
        self._assert_guarded_approvals(run_id, RunStatus.PAUSED)
        self.assertEqual(self._snapshot(run_id)["run"]["summary"], "Run limit reached")

    def test_pending_stop_guards_approval_and_policy_switch(self) -> None:
        run_id = self._seed_run()
        self.store.request_run_stop(run_id)
        self._assert_guarded_approvals(run_id, RunStatus.PAUSED)
        self.assertTrue(self.store.is_stop_requested(run_id))

    def test_executor_lock_guards_approval_and_policy_switch(self) -> None:
        run_id = self._seed_run()
        token = self.store.claim_run_execution(run_id)
        self.addCleanup(self.store.release_run_execution, run_id, token)
        self._assert_guarded_approvals(run_id, RunStatus.WAITING_HUMAN)
        self.assertTrue(self.store.has_run_executor(run_id))

    def test_pause_committed_between_approval_and_daemon_launch_takes_precedence(self) -> None:
        run_id = self._seed_run()
        chosen = self._open(run_id, _A)
        settle = self.store.resolve_decision
        other_client = StateStore(self.store.db_path)

        def settle_then_pause(*args: Any, **kwargs: Any) -> ResolveDecisionResult:
            result = settle(*args, **kwargs)
            self.assertTrue(result["should_start_daemon"])
            other_client.pause_run(run_id)
            return result

        with patch.object(self.store, "resolve_decision", side_effect=settle_then_pause):
            status, _, body = self.send_json(f"/api/runs/{run_id}/resolve", {
                "task_id": _A, "choice": "approve", "decision_id": chosen, "idempotency_key": "last-approval",
            })
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"ok": True, "run_id": run_id, "task_id": _A, "status": RunStatus.PAUSED})
        snapshot = self._snapshot(run_id)
        self.assertEqual(snapshot["run"]["status"], RunStatus.PAUSED)
        self.assertEqual(snapshot["open_decisions"], [])
        self.assertEqual(self.spawn_calls, [])

    def test_answer_without_a_target_is_refused_while_several_decisions_wait(self) -> None:
        run_id = self._seed_run()
        scope = self._open(run_id, _A)
        signoff = self.store.open_decision(run_id, "milestone_signoff", "M1", None, "a" * 40)
        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                status, body = self._resolve(run_id, decision=decision)
                self.assertEqual((status, body["code"]), (409, "RUN_STATE_CONFLICT"), body)
                self.assertIn(scope, body["error"])
                self.assertIn(signoff, body["error"])
                self.assertEqual({row["decision_id"] for row in body["open_decisions"]}, {scope, signoff})
        self.assertEqual(len(self.store.list_open_decisions(run_id)), 2)
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.WAITING_HUMAN)

        self.assertEqual(self._resolve(run_id, decision_id=signoff)[0], 200)
        # The last one left can still be answered by an older client.
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run_id)], [scope])
        self.assertEqual(self._resolve(run_id)[0], 200)
        self.assertEqual(self.store.list_open_decisions(run_id), [])

    def test_legacy_approval_preserves_pause(self) -> None:
        run_id = self._seed_run()
        self.store.update_task(run_id, _A, status=TaskStatus.WAITING_HUMAN)
        self.store.pause_run(run_id)
        status, body = self._resolve(run_id, auto_approve_same_kind=False)
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["daemon_pid"])
        self.assertEqual(self._snapshot(run_id)["run"]["status"], RunStatus.PAUSED)
        self.assertEqual(self.store.get_task(run_id, _A)["status"], TaskStatus.PENDING)
        self.assertEqual(self.spawn_calls, [])

    def test_spawn_failure_keeps_approval_and_same_key_retry_has_no_side_effects(self) -> None:
        run_id = self._seed_run()
        chosen = self._open(run_id, _A)
        request = {"decision_id": chosen, "idempotency_key": "last-approval", "expected_policy_version": 1}
        with patch.object(self.server, "daemon_spawner", side_effect=OSError("start failed")) as start:
            failure = self._resolve(run_id, **request)
            self.assertEqual(failure[0], 500, failure[1])
            self.assertIn("start failed", failure[1]["error"])
            paused = self._snapshot(run_id)
            self.assertEqual(paused["run"]["status"], RunStatus.PAUSED)
            self.assertEqual(paused["open_decisions"], [])
            self.assertEqual(self.store.get_task(run_id, _A)["status"], TaskStatus.PENDING)
            self.assertEqual(self._resolve(run_id, **request), failure)
            self.assertEqual(self._snapshot(run_id)["events"], paused["events"])
            start.assert_called_once_with(self.repo, self.config_path, run_id)

        status, _, resumed = self.send_json(f"/api/runs/{run_id}/control", {"action": "resume"})
        self.assertEqual((status, resumed["status"], resumed["daemon_pid"]), (200, RunStatus.RUNNING, 4242))
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])
        self.assertEqual(len(events_of_kind(self.store, run_id, "human_decision")), 1)
        self.assertEqual(len(events_of_kind(self.store, run_id, "daemon_spawn_failed")), 1)

    def test_invalid_policy_and_resolve_requests_leave_the_run_untouched(self) -> None:
        run_id = self._seed_run()
        chosen = self._open(run_id, _A)
        before = self._snapshot(run_id)
        bad_policy_fields = (
            {"gates": ["task_scope_amendment"]}, {"gates": ["final_merge", "merge_conflict"]},
            {"gates": ["final_merge", False]}, {"gates": "final_gate_only"},
            {"expected_policy_version": True}, {"idempotency_key": " "},
        )
        for fields in bad_policy_fields:
            with self.subTest(policy=fields):
                status, body = self._policy(run_id, **fields)
                self.assertEqual(status, 400, body)
        bad_resolve_fields = (
            {"auto_approve_same_kind": "false"}, {"expected_policy_version": True},
            {"source": "unknown"}, {"idempotency_key": 3},
        )
        for fields in bad_resolve_fields:
            with self.subTest(resolve=fields):
                status, body = self._resolve(run_id, decision_id=chosen, **fields)
                self.assertEqual(status, 400, body)
        after = self._snapshot(run_id)
        for field in ("approval_policy", "open_decisions", "tasks", "events"):
            self.assertEqual(after[field], before[field])
        self.assertEqual(self.spawn_calls, [])

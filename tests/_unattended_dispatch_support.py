"""Shared fixtures and helpers for unattended dispatch tests."""
import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from tests.test_limit_circuit_breaker import _format_toml_limits, _single_task_plan
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import RunLimitPause
from vibebaton.unattended import PhaseLimits


def compete(repo, rid, barrier, key):
    store = StateStore(repo / ".baton/state.sqlite", workspace=repo)
    engine = OrchestrationEngine(repo, HotReloadConfig(repo / ".baton/baton.toml"), store)
    barrier.wait(timeout=30)
    try:
        asyncio.run(engine._invoke_role(rid, "tactical_planner", "plan", repo, key, {}))
    except RunLimitPause:
        pass


def incomplete_review(prompt, verdict):
    reply = json.loads(fx.pass_review(prompt))
    reply.update(verdict=verdict, blocking_issues=[dict(
        file="out/T1.txt", tier="blocking", category="content", line=1,
        criterion="AC-1", message="Incomplete output", suggested_fix="Finish output",
        verification="Inspect contents")])
    return reply


def repair_reply(call):
    return dict(candidate_id=call["candidate_id"], repairs=[dict(
        id="B001", action="as_suggested", files=["out/T1.txt"],
        reason="Finish output", verification="Inspect contents")])


class DispatchTestBase:
    def setUp(self):
        fixture = self.enterContext(LineageFixture())
        self.git = fixture.git
        self.enterContext(patch.dict(os.environ, HOME=str(fixture.root), USERPROFILE=str(fixture.root),
                                     GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                                     VIBEBATON_DISABLE_MODEL_SYNC="1"))
        self.repo = fixture.repo.resolve()
        baton = self.repo / ".baton"
        baton.mkdir()
        self.rfc = baton / "00_RFC.md"
        self.rfc.write_text("# Feature\n## Verification & Acceptance Criteria\n1. Write output.\n")
        self.config = baton / "baton.toml"
        self.config.write_text(_format_toml_limits(max_invocations=1) + "\n[unattended]\nenabled = true\n")
        self._restart()
        self.plan = _single_task_plan()
        self.calls = []
        self.enterContext(patch("vibebaton.engine.run_provider_cli", self.provider))
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))

    def _restart(self):
        self.store = StateStore(self.repo / ".baton/state.sqlite", workspace=self.repo)
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)

    def _limited_run(self, invocations, **kwargs):
        rid = self.engine.create_run(self.rfc, **kwargs)
        self.store.update_phase_limits(rid, PhaseLimits(invocations, 0, 0, 0))
        return rid

    async def provider(self, provider, *, extra_env, workdir, prompt, **kwargs):
        role = extra_env["VIBEBATON_ROLE"]
        self.calls.append(role)
        if role.startswith("panel_"):
            text = "# Report"
        elif role == "tactical_planner":
            text = json.dumps(self.plan)
        elif role == "critical_executor":
            (workdir / "fixed.txt").write_text("fixed")
            text = "repaired"
        elif role == "bulk_worker":
            await asyncio.sleep(0.1)
            output = workdir / "out"
            output.mkdir(exist_ok=True)
            (output / (extra_env["VIBEBATON_TASK_ID"] + ".txt")).write_text("done")
            text = "implemented"
        else:
            text = fx.pass_review(prompt)
            if role == "milestone_reviewer" and (workdir / "fixed.txt").exists():
                text = json.dumps(dict(json.loads(text), delta_result="related"))
        return CLIResult("ok", 0, text, "", 30, [], cost_usd=0.75)

    def events(self, rid, kind):
        return [json.loads(e["payload_json"]) for e in self.store.get_events(rid, limit=-1) if e["kind"] == kind]

    def state(self, rid):
        self.assertFalse(self.events(rid, "limits_in_force"))
        return compute_run_limit_state(self.store.get_events(rid, limit=-1))

    def _configure_writer_backup(self, *, critical=False):
        config = self.config.read_text()
        backup = config[config.index("[providers.fake]"):config.index("[roles.")].replace("providers.fake", "providers.backup")
        fallback = '\nfallback = [{provider="backup", model="backup-model"}]'
        config = config.replace("[roles.bulk_worker]", backup + "[roles.bulk_worker]" + fallback)
        if critical:
            config = config.replace("[roles.critical_executor]", "[roles.critical_executor]" + fallback)
        self.config.write_text(config)
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)

    def _authorize_fix_backup(self, role="critical_executor"):
        from tests.test_repair_routing import entry
        from vibebaton.review_repair import RepairTarget

        self._configure_writer_backup(critical=role == "critical_executor")
        target = RepairTarget.from_spec(role, "backup", "backup-model")
        self.enterContext(patch("vibebaton.model_catalog.get_model_catalog", return_value={"models": [entry(target)]}))

    async def _paused_repair_gate(self, *, dirty, overlap=False, cooldown=None,
                                  primary_failure=None, charged_error=False):
        from tests.test_repair_task_sequences import TaskSequenceTests
        from vibebaton.engine import RepairGateFailed
        from vibebaton.review_repair import NodeKey

        task = self.plan["milestones"][0]["tasks"][0]
        task.update(max_self_heal=1, verify_cmd=f'"{sys.executable}" -c "assert open(\'out/T1.txt\').read() != \'broken\'"')
        rid = self.engine.create_run(self.rfc)
        limit = 5 if overlap or primary_failure == "auth_failed" else 4
        self.store.update_phase_limits(rid, PhaseLimits(limit, 0, 0, 0))
        node = NodeKey(rid, "task", "T1")
        writes = []
        if overlap:
            validate = self.engine.validate_candidate
            pending = asyncio.get_running_loop().create_future()
            other = dict(purpose="task_execute", call_id="other", node_kind="task", target_id="T2", cycle=0,
                         artifact_key="T2_exec_1", role="bulk_worker", provider="fake", model="fake-model")

            def settle():
                self.store.log_event(rid, "role_completed", task_id="T2", payload=dict(other, status="ok"))
                self.engine._phase_calls.pop(pending)
                pending.set_result(None)

            async def competing_gate(*args, **kwargs):
                try:
                    return await validate(*args, **kwargs)
                except RepairGateFailed:
                    self.store.log_event(rid, "role_invoked", task_id="T2", payload=other)
                    self.engine._phase_calls[pending] = rid
                    self.assertEqual(self.state(rid)["hits"], ["max_invocations"])
                    self.assertIsNone(self.state(rid)["limit_pause"])
                    asyncio.get_running_loop().call_soon(settle)
                    raise

            self.engine.validate_candidate = competing_gate

        async def provider(target, **kwargs):
            call = self.events(rid, "role_invoked")[-1]
            if call["purpose"] == "task_review":
                state = self.store.get_repair_state(node)
                if writes:
                    reply = TaskSequenceTests.review_raw(self, state, "PASS")
                else:
                    verdict = "MINOR_FIX" if cooldown == "backup" else "MAJOR_REWORK"
                    reply = incomplete_review(kwargs["prompt"], verdict)
            elif call["purpose"] == "task_repair":
                path = kwargs["workdir"] / "out/T1.txt"
                if primary_failure and call["attempt"] == 1:
                    if primary_failure == "auth_failed":
                        return CLIResult("auth_failed", 1, "", "expired", 1, ["offline"])
                    return CLIResult("error", 127, "", "missing", 0, [], failure_kind="startup_error")
                writes.append(path.read_text())
                if cooldown and len(writes) == 1:
                    return self._repair_failure_at_limit(charged_error)
                if cooldown:
                    self.store.reset_provider_backoff("fake")
                path.write_text("broken" if len(writes) == 1 else "complete")
                reply = repair_reply(call)
            elif call["purpose"] == "milestone_review":
                reply = json.loads(fx.pass_review(kwargs["prompt"]))
                reply["issue_checks"] = [dict(id="task/T1/B001", result="resolved", refs=["H1"],
                                              evidence="The final output is complete")]
            else:
                return await self.provider(target, **kwargs)
            return CLIResult("ok", 0, json.dumps(reply), "", 1, [])

        with patch("vibebaton.engine.run_provider_cli", provider):
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
            path = Path(self.store.get_task(rid, "T1")["worktree_path"]) / "out/T1.txt"
            self.assertEqual(writes, ["done"])
            if cooldown:
                self.assertEqual(path.read_text(), "done")
                self.assertEqual(self.state(rid)["usage"]["invocations"], limit)
                if charged_error:
                    self.assertAlmostEqual(self.state(rid)["usage"]["reported_cost_usd"], 1.8)
                if primary_failure:
                    first, second = [p for p in self.events(rid, "role_completed") if p.get("purpose") == "task_repair"]
                    outcome = first["failure_kind"] if primary_failure == "startup_error" else first["status"]
                    self.assertEqual((outcome, second["status"]), (primary_failure, "rate_limited"))
                    self.store.reset_provider_backoff("backup")
                elif cooldown == "fake":
                    self.store.reset_provider_backoff("fake")
            if dirty:
                path.write_text("user edit")
            self._restart()
            self.store.update_phase_limits(rid, PhaseLimits(12, 0, 0, 0))
            result = await self.engine.resume_run(rid)
        if dirty:
            self.assertEqual(path.read_text(), "user edit")
            self.assertEqual(writes, ["done"])
            self.assertNotEqual(result, "READY_FOR_FINAL_GATE")
            return
        self.assertEqual(result, "READY_FOR_FINAL_GATE", (self.store.get_run(rid)["summary"], self.events(rid, "repair_stopped")))
        self.assertEqual(writes, ["done", "done" if cooldown else "broken"])
        if cooldown:
            self.assertEqual(self.state(rid)["usage"]["reworks"], 1)
        calls = [p for p in self.events(rid, "role_completed") if p.get("purpose") == "task_repair"]
        if charged_error:
            self.assertEqual([p["status"] for p in calls], ["error", "ok"])
            self.assertAlmostEqual(self.state(rid)["usage"]["reported_cost_usd"], 1.8)
        if cooldown:
            expected = ["fake", "backup", "backup"] if primary_failure else ["fake", cooldown]
            self.assertEqual([p["provider"] for p in calls], expected)
        attempts = [(1, 1), (1, 2), (1, 3)] if primary_failure else [(1, 1), (1, 2)]
        self.assertEqual([(p["round"], p["attempt"]) for p in calls], attempts)
        self.assertEqual(len({p["candidate_id"] for p in calls}), 1)
        self.assertEqual(self.store.get_repair_state(node).rounds[0].allowed_files, ("out/T1.txt",))
        refunds = 1 if primary_failure == "startup_error" else 0
        self.assertEqual(self.state(rid)["usage"]["invocations"], len(self.events(rid, "role_invoked")) - refunds)

    async def _milestone_with_backup(self, *, auth_failed=False, charged_error=False):
        self._authorize_fix_backup()
        await self._paused_milestone_repair(expected="backup", auth_failed=auth_failed, charged_error=charged_error)

    async def _paused_milestone_repair(self, *, dirty=False, expected="fake", auth_failed=False,
                                       gate=False, charged_error=False):
        milestone = self.plan["milestones"][0]
        milestone["tasks"][0]["reviewer_role"] = None
        milestone["gate_commands"] = [f'"{sys.executable}" -c "open(\'out/T1.txt\').close()"']
        if gate:
            milestone["gate_commands"] = [f'"{sys.executable}" -c "assert open(\'out/T1.txt\').read() != \'broken\'"']
        rid = self._limited_run(5 if auth_failed else 4)
        attempts = []

        async def provider(target, **kwargs):
            call = self.events(rid, "role_invoked")[-1]
            if call["purpose"] == "milestone_review":
                if attempts:
                    reply = json.loads(fx.pass_review(kwargs["prompt"]))
                    issue = "milestone/M1/B001"
                    reply.update(delta_result="related", issue_checks=[dict(
                        id=issue, result="resolved", refs=["H1"], evidence="Output is complete")],
                        change_checks=[dict(id="H1", issue_ids=[issue], result="related", evidence="Output completed")])
                else:
                    reply = incomplete_review(kwargs["prompt"], "MINOR_FIX")
            elif call["purpose"] == "milestone_repair":
                path = kwargs["workdir"] / "out/T1.txt"
                if auth_failed and call["attempt"] == 1:
                    return CLIResult("auth_failed", 1, "", "expired", 1, ["offline"])
                attempts.append(path)
                if len(attempts) == 1 and not gate:
                    return self._repair_failure_at_limit(charged_error)
                self.store.reset_provider_backoff("fake")
                path.write_text("broken" if gate and len(attempts) == 1 else "complete")
                reply = repair_reply(call)
            else:
                return await self.provider(target, **kwargs)
            return CLIResult("ok", 0, json.dumps(reply), "", 1, [])

        with patch("vibebaton.engine.run_provider_cli", provider):
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED", self.events(rid, "milestone_blocked"))
            path, = attempts
            self.assertEqual(path.read_text(), "broken" if gate else "done")
            if gate:
                self.assertEqual(len(self.events(rid, "milestone_fix_applied")), 1)
                self.assertFalse(self.events(rid, "gate_receipt")[-1]["passed"])
            self.assertEqual(self.state(rid)["usage"]["invocations"], 5 if auth_failed else 4)
            if charged_error:
                self.assertAlmostEqual(self.state(rid)["usage"]["reported_cost_usd"], 1.8)
            if dirty:
                path.write_text("user edit")
            self._restart()
            if auth_failed or expected == "fake":
                self.store.reset_provider_backoff(expected)
            self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 0))
            result = await self.engine.resume_run(rid)
        if dirty:
            self.assertEqual(path.read_text(), "user edit")
            self.assertEqual(attempts, [path])
            self.assertNotEqual(result, "READY_FOR_FINAL_GATE")
            return
        self.assertEqual(result, "READY_FOR_FINAL_GATE", self.events(rid, "milestone_blocked"))
        calls = [p for p in self.events(rid, "role_completed") if p.get("purpose") == "milestone_repair"]
        sequence = [(1, 1, "fake"), (1, 2, expected)]
        if auth_failed:
            sequence.append((1, 3, "backup"))
        self.assertEqual([(p["round"], p["attempt"], p["provider"]) for p in calls], sequence)
        self.assertEqual(len({p["candidate_id"] for p in calls}), 1)
        statuses = ["auth_failed", "rate_limited", "ok"] if auth_failed else ["rate_limited", "ok"]
        if charged_error:
            statuses = ["error", "ok"]
            self.assertAlmostEqual(self.state(rid)["usage"]["reported_cost_usd"], 1.8)
        if gate:
            statuses = ["ok", "ok"]
            self.assertTrue(calls[-1]["self_heal"])
            self.assertTrue(self.events(rid, "gate_receipt")[-1]["passed"])
        self.assertEqual([p["status"] for p in calls], statuses)
        self.assertEqual(len(self.events(rid, "milestone_fix_round")), 2 if gate else 1)
        self.assertEqual(len(self.events(rid, "milestone_fix_applied")), 2 if gate else 1)
        usage = self.state(rid)["usage"]
        # Each logical write counts once. Its cooldown retry does not add another.
        self.assertEqual((usage["invocations"], usage["reworks"]), (7 if auth_failed else 6, 2 if gate else 1))

    async def _repair_with_backup(self, primary_failure=None, *, charged_error=False):
        self._authorize_fix_backup("bulk_worker")
        await self._paused_repair_gate(dirty=False, cooldown="backup", primary_failure=primary_failure,
                                       charged_error=charged_error)

    @staticmethod
    def _repair_failure_at_limit(charged_error):
        if charged_error:
            return CLIResult("error", 1, "", "provider failed", 1, ["offline"], cost_usd=0.3)
        return CLIResult("rate_limited", 1, "", "cooldown", 1, ["offline"], retry_after_sec=180)

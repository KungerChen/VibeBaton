"""Phase 33 §5. Exercise real executor locks and dispatches with an offline CLI."""
import asyncio
import json
import multiprocessing
import os
import subprocess
import sys
import threading
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from tests.test_limit_circuit_breaker import _format_toml_limits, _single_task_plan
from vibebaton import cli, mcp_server
from vibebaton.cli_runner import CLIResult
from vibebaton.config import FallbackTarget, HotReloadConfig
from vibebaton.db import ActiveRunError, StateStore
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


class DispatchTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_two_processes_one_slot_and_live_executor_exclusion(self):
        rid = self._limited_run(1)
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        workers = [ctx.Process(target=compete, args=(self.repo, rid, barrier, key)) for key in ("left", "right")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(45)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual(len(self.events(rid, "role_invoked")), 1)
        self.assertEqual(len(self.events(rid, "role_completed")), 1)
        self.assertEqual(self.state(rid)["hits"], ["max_invocations"])
        token = self.store.claim_run_execution(rid)
        try:
            self.store.update_phase_limits(rid, PhaseLimits(2, 0, 0, 0))
            with self.assertRaises(ActiveRunError):
                await self.engine.resume_run(rid)
        finally:
            self.store.release_run_execution(rid, token)
        other = StateStore(self.store.db_path, workspace=self.repo.parent)
        self.assertIsNone(other.unattended_snapshot(rid))
        with self.assertRaises(ValueError):
            other.resume_run(rid)
        self.store.resume_run(rid)
        self.assertEqual(self.state(rid)["usage"]["invocations"], 1)

    def _panel_with_backup(self, invocations=3, *, earlier_backups=()):
        rid = self._limited_run(invocations, mode="panel")
        cfg = self.engine.cfg
        cfg.providers["reserve"] = replace(cfg.providers["fake"], name="reserve")
        cfg.policies.max_quota_sleep_sec = 60
        invoke = partial(
            self.engine._invoke_panel_provider, rid, provider="fake", model="test", prompt="read",
            fallback=[*earlier_backups, FallbackTarget("reserve", "test")], cwd=self.repo,
        )
        return rid, invoke

    async def _panel_with_limited_primary(self, limited):
        rid, invoke = self._panel_with_backup()
        ok = CLIResult("ok", 0, "report", "", 30, [], cost_usd=0.75)
        primary = self.engine.cfg.providers["fake"]
        primary.max_concurrency = 1

        async def check_member(key):
            result = await invoke(artifact_key=key)
            self.assertEqual(result.status, "ok")
            quota = self.store.get_provider_quota("fake")
            self.assertEqual((quota["quota_kind"], quota["reset_at"], quota["cooldown_hits"]),
                             (limited.quota_kind, limited.reset_at or 0, 1))

        with patch("vibebaton.engine.run_provider_cli", side_effect=[limited, ok, ok]):
            await check_member("panel_first")
            # A known unavailable primary need not release its slot before the backup runs.
            async with self.engine._provider_slot(primary):
                await asyncio.wait_for(check_member("panel_second"), 3)
        self.assertEqual([p["provider"] for p in self.events(rid, "role_invoked")], ["fake", "reserve", "reserve"])
        self.assertEqual(len(self.events(rid, "quota_rate_limited")), 1)
        state = self.state(rid)
        usage = state["usage"]
        self.assertEqual((state["pending"], usage["reported_cost_usd"], usage["invocations"]), (0, 1.75, 3))
        self.assertEqual(usage["model_duration_sec"], 61)

    async def test_panel_skips_known_billing_exhaustion_without_charging_twice(self):
        await self._panel_with_limited_primary(CLIResult(
            "rate_limited", 402, "", "balance", 1, [], quota_kind="billing_exhausted", cost_usd=0.25))

    async def test_panel_skips_short_cooldown_for_ready_backup(self):
        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=AssertionError("ready backup")):
            await self._panel_with_limited_primary(CLIResult(
                "rate_limited", 429, "", "limited", 1, [], retry_after_sec=30, quota_kind="window_cooldown", cost_usd=0.25))

    async def test_panel_keeps_last_real_limit_without_retrying_a_skipped_model(self):
        rid, invoke = self._panel_with_backup(earlier_backups=[FallbackTarget("fake", "other")])

        async def limited(provider, **kwargs):
            return CLIResult("rate_limited", 429, "", provider.name, 1, [], retry_after_sec=30, cost_usd=0.25)

        with (patch("vibebaton.engine.run_provider_cli", limited),
              patch.object(self.engine, "_wait_provider_cooldown", side_effect=AssertionError("repeated wait"))):
            result = await invoke(artifact_key="panel_once")
        self.assertEqual((result.status, result.stderr), ("rate_limited", "reserve"))
        self.assertEqual([p["provider"] for p in self.events(rid, "role_invoked")], ["fake", "reserve"])
        self.assertEqual(self.state(rid)["usage"]["reported_cost_usd"], 0.5)

    async def test_panel_skipped_backup_does_not_replace_a_real_limit(self):
        rid, invoke = self._panel_with_backup()
        paid = CLIResult("rate_limited", 429, "", "actual 429", 1, [], retry_after_sec=120, cost_usd=0.25)
        with patch("vibebaton.engine.run_provider_cli", return_value=paid):
            for kind in ("window_cooldown", "billing_exhausted"):
                self.store.reset_provider_backoff("fake")
                self.store.trigger_provider_cooldown("reserve", [180], "other request", quota_kind=kind)
                result = await invoke(artifact_key=f"panel_{kind}")
                call_id = self.events(rid, "role_invoked")[-1]["call_id"]
                self.assertEqual(result, replace(paid, call_id=call_id, artifact_key=f"panel_{kind}"))
        self.assertEqual([p["provider"] for p in self.events(rid, "role_invoked")], ["fake", "fake"])
        self.assertEqual(self.state(rid)["usage"]["reported_cost_usd"], 0.5)

    async def test_panel_losing_a_ready_backup_still_reports_quota(self):
        from vibebaton.engine import _ProviderQuotaExhausted

        rid, invoke = self._panel_with_backup(1)
        self.store.trigger_provider_cooldown("fake", [120], "initial")
        dispatch = self.engine._dispatch_provider

        async def shift(*args, **kwargs):
            name = args[3].name
            self.store.trigger_provider_cooldown(name, [120], "busy while queued")
            self.store.reset_provider_backoff("fake" if name == "reserve" else "reserve")
            result = await dispatch(*args, **kwargs)
            if name == "fake":  # The backup becomes unavailable just after its last readiness check.
                self.store.trigger_provider_cooldown("reserve", [180], "other request")
            return result

        with patch.object(self.engine, "_dispatch_provider", shift), self.assertRaises(_ProviderQuotaExhausted):
            await invoke(artifact_key="panel_race")
        self.assertEqual(self.events(rid, "role_invoked"), [])

    async def test_panel_tries_authorized_backup_when_reset_exceeds_wait_limit(self):
        import time
        await self._panel_with_limited_primary(CLIResult(
            "rate_limited", 429, "", "limited", 1, [], quota_kind="window_cooldown", cost_usd=0.25,
            reset_at=time.time() + 7200, reliable_reset=True))

    async def test_panel_rechecks_cooldown_when_a_startup_refunds_the_last_call(self):
        rid, invoke = self._panel_with_backup(1)
        self.engine.cfg.providers["fake"].max_concurrency = 2

        async def provider(target, **kwargs):
            if kwargs["model"] == "refund":
                await asyncio.sleep(0)  # The other member is waiting for the last reservation.
                self.store.trigger_provider_cooldown("fake", [120], "another request")
                return CLIResult("error", 127, "", "missing", 0, [], failure_kind="startup_error")
            return await self.provider(target, **kwargs)

        with patch("vibebaton.engine.run_provider_cli", provider):
            await asyncio.gather(*(invoke(model=key, artifact_key=f"panel_{key}") for key in ("refund", "waiting")))
        self.assertEqual([p["provider"] for p in self.events(rid, "role_invoked")], ["fake", "reserve"])
        self.assertEqual(self.state(rid)["usage"]["invocations"], 1)

    async def test_panel_rechecks_backup_availability_after_waiting_for_a_healthy_slot(self):
        rid, invoke = self._panel_with_backup()

        async def expire(run, provider, seconds, **kwargs):
            self.store.reset_provider_backoff(provider)

        with patch.object(self.engine, "_wait_provider_cooldown", expire):
            for key, queued, main_wait, backup_wait in (
                ("both_limited", "fake", 30, 180),
                ("backup_ready", "fake", 30, 0),
                ("primary_back", "reserve", 0, 180),
            ):
                seat = self.engine.cfg.providers[queued]
                seat.max_concurrency = 1
                async with self.engine._provider_slot(seat):
                    call = asyncio.create_task(invoke(artifact_key=f"panel_{key}"))
                    await asyncio.sleep(0)
                    self.assertFalse(call.done())
                    for name, delay in (("fake", main_wait), ("reserve", backup_wait)):
                        if delay:
                            self.store.trigger_provider_cooldown(name, [delay], "busy")
                        else:
                            self.store.reset_provider_backoff(name)
                self.assertEqual((await call).status, "ok")
        self.assertEqual([p["provider"] for p in self.events(rid, "role_invoked")], ["fake", "reserve", "fake"])
        self.assertEqual(len(self.events(rid, "quota_cooldown_wait")), 1)

    def _assert_panel_planned(self, rid, *, invocations=5, duration=150, cost=3.75):
        self.assertEqual(len(set(self.calls)), 5)
        self.assertEqual(self.calls[-2:], ["panel_synthesizer", "tactical_planner"])
        usage = self.state(rid)["usage"]
        self.assertEqual((usage["invocations"], usage["model_duration_sec"], usage["reported_cost_usd"]),
                         (invocations, duration, cost))

    async def test_panel_reuses_settled_members_and_counts_synthesis_once(self):
        rid = self.engine.create_run(self.rfc, mode="panel")
        for n in range(1, 6):
            self.store.update_phase_limits(rid, PhaseLimits(n, 0, 0, 0))
            execute = self.engine.execute_run if n == 1 else self.engine.resume_run
            self.assertEqual(await execute(rid), "PAUSED")
            self.assertEqual(len(self.calls), n)
            usage = self.state(rid)["usage"]
            self.assertEqual((usage["invocations"], usage["reported_cost_usd"]), (n, n * 0.75))
        self._assert_panel_planned(rid)
        self.assertEqual([p["purpose"] for p in self.events(rid, "role_invoked")], ["panel"] * 4 + ["planning"])
        for n in (6, 7):
            self.store.update_phase_limits(rid, PhaseLimits(n, 0, 0, 0))
            await self.engine.stop_run_for_replan(rid)
            rid = self.engine.create_run(self.rfc, parent_run_id=rid)
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
            self._restart()
            self.assertEqual(self.state(rid)["usage"]["invocations"], n)
            self.assertEqual(len(self.calls), n)

    async def test_panel_manual_pauses_reuse_only_completed_members(self):
        rid = self._limited_run(5, mode="panel")

        async def pause(provider, **kwargs):
            result = await self.provider(provider, **kwargs)
            self.store.pause_run(rid)
            return result

        with patch("vibebaton.engine.run_provider_cli", pause):
            for step in (1, 2):
                run = self.engine.execute_run if step == 1 else self.engine.resume_run
                self.assertEqual(await run(rid), "PAUSED")
                self.assertEqual(len(set(self.calls)), step)
                self.assertFalse(self.events(rid, "limit_reached"))
                self._restart()
        self.assertEqual(await self.engine.resume_run(rid), "PAUSED")
        self._assert_panel_planned(rid)
        self.assertEqual(len(self.events(rid, "panel_member_completed")), 3)

    async def test_panel_rechecks_report_and_prompt_on_limit_resume(self):
        rid = self._limited_run(1, mode="panel")
        self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
        member, = self.events(rid, "panel_member_completed")
        report = Path(member["output_path"])
        report.write_bytes(b"# Report\r\n")  # Same preview, different file.
        self.store.update_phase_limits(rid, PhaseLimits(2, 0, 0, 0))
        self.assertEqual(await self.engine.resume_run(rid), "PAUSED")
        self.assertEqual(report.read_bytes(), b"# Report")
        template = self.repo / "prompts/panel_specialist.md"
        template.parent.mkdir(exist_ok=True)
        template.write_text("Different request: {{rfc}}", encoding="utf-8")
        self.store.update_phase_limits(rid, PhaseLimits(3, 0, 0, 0))
        self.assertEqual(await self.engine.resume_run(rid), "PAUSED")
        self.assertEqual(self.calls, [f"panel_{member['member_id']}"] * 3)

    @staticmethod
    def _offline_panel():
        failed = CLIResult("error", 1, "", "service offline", 2, [], cost_usd=0.10)
        return patch("vibebaton.engine.run_provider_cli", return_value=failed)

    async def _panel_failure_while_pausing(self, *, manual):
        rid = self._limited_run(8 if manual else 3, mode="panel")
        other = StateStore(self.store.db_path, workspace=self.repo)
        update = self.store.update_run_status

        def pause_before_write(run, status, **kwargs):
            if manual and status == "FAILED":
                other.pause_run(run, summary="Operator paused")
            update(run, status, **kwargs)

        with (patch.object(self.store, "update_run_status", pause_before_write),
              patch.object(self.engine, "_after_run_failed", return_value=None) as diagnose,
              self._offline_panel()):
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
        diagnose.assert_not_awaited()
        self.assertEqual(other.get_run(rid)["status"], "PAUSED")
        if manual:
            self.assertEqual(other.get_run(rid)["summary"], "Operator paused")
        self.assertEqual(len(self.events(rid, "run_exception")), 1)
        self.assertEqual([p["category"] for p in self.events(rid, "human_attention_required")], ["paused"])
        self.assertEqual(self.state(rid)["usage"]["reported_cost_usd"], 0.30)

    async def test_panel_failure_at_limit_sends_only_pause(self):
        await self._panel_failure_while_pausing(manual=False)

    async def test_panel_failure_cannot_override_a_concurrent_manual_pause(self):
        await self._panel_failure_while_pausing(manual=True)

    async def test_panel_retry_does_not_reuse_failures_from_a_previous_limit_pause(self):
        rid = self._limited_run(1, mode="panel")
        with self._offline_panel() as offline:
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
            self.store.update_phase_limits(rid, PhaseLimits(8, 0, 0, 0))
            self.assertEqual(await self.engine.resume_run(rid), "FAILED")
            self.assertEqual(offline.await_count, 3)
        self._restart()
        self.store.retry_failed_run(rid, resume_message="Service recovered")
        self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
        self._assert_panel_planned(rid, invocations=8, duration=156, cost=4.05)

    async def test_two_ready_tasks_drain_last_writer_before_lock_handoff(self):
        tasks = self.plan["milestones"][0]["tasks"]
        tasks.append(dict(tasks[0], id="T2"))
        tasks[0]["reviewer_role"] = None
        rid = self.engine.create_run(self.rfc)
        self.store.update_phase_limits(rid, PhaseLimits(2, 1, 1, 0))
        self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
        self.assertFalse(self.store.has_run_executor(rid))
        self.assertEqual(self.calls, ["tactical_planner", "bulk_worker"])
        self.assertEqual(len(self.events(rid, "role_completed")), 2)
        self.assertEqual(self.state(rid)["hits"], ["max_invocations", "max_model_minutes", "max_reported_cost_usd"])
        self.assertEqual(self.state(rid)["usage"]["reported_cost_usd"], 1.5)
        self.assertEqual(len(self.events(rid, "phase_task_sealed")), 1)
        for limits in (PhaseLimits(3, 1, 2, 0), PhaseLimits(3, 2, 1.5, 0)):
            with self.assertRaises(ValueError):
                self.store.update_phase_limits(rid, limits)
        with self.assertRaises(ActiveRunError):
            await self.engine.resume_run(rid)
        self.store.update_phase_limits(rid, PhaseLimits(10, 10, 10, 0))
        self.assertEqual(await self.engine.resume_run(rid), "READY_FOR_FINAL_GATE",
                         (self.store.get_run(rid)["summary"], self.events(rid, "repair_stopped")))
        self.assertEqual(self.calls.count("bulk_worker"), 2)
        self.assertEqual(self.state(rid)["usage"]["invocations"], len(self.calls))

    async def test_phase_stop_after_failed_first_gate_resumes_sealed_self_heals(self):
        task = self.plan["milestones"][0]["tasks"][0]
        task.update(max_self_heal=2, verify_cmd=f'"{sys.executable}" -c "assert open(\'out/T1.txt\').read() == \'3\'"')
        rid = self.engine.create_run(self.rfc)
        writes = []

        async def writer(provider, **kwargs):
            path = kwargs["workdir"] / "out/T1.txt"
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "bulk_worker":
                writes.append((path.read_text() if path.exists() else "", kwargs["prompt"]))
            result = await self.provider(provider, **kwargs)
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "bulk_worker":
                path.write_text(str(len(writes)))
            return result

        await self._resume_two_writes(rid, writer)
        self.assertEqual([content for content, _ in writes], ["", "1", "2"])
        for _, prompt in writes[1:]:
            self.assertIn("Mechanical verification gate FAILED", prompt)

    async def _resume_two_writes(self, rid, writer):
        with patch("vibebaton.engine.run_provider_cli", writer):
            for n in (1, 2, 3):
                self.store.update_phase_limits(rid, PhaseLimits(n + 1 if n < 3 else 10, 0, 0, 0))
                run = self.engine.execute_run if n == 1 else self.engine.resume_run
                self.assertEqual(await run(rid), "PAUSED" if n < 3 else "READY_FOR_FINAL_GATE",
                                 (self.store.get_run(rid)["summary"], self.events(rid, "repair_stopped")))
                self.assertEqual(self.store.get_task(rid, "T1")["attempts"], n)
                self.assertEqual(len(self.events(rid, "task_allocated")), n)
                self.assertEqual(self.state(rid)["usage"]["invocations"], len(self.calls))
                self.assertEqual(self.state(rid)["usage"]["reworks"], n - 1)
                self._restart()
        self.assertIn("task_review", [p["purpose"] for p in self.events(rid, "role_invoked")])

    async def test_whitelist_parks_clean_then_mixed_writes_before_self_healing(self):
        task = self.plan["milestones"][0]["tasks"][0]
        task.update(max_self_heal=2, verify_cmd=f'"{sys.executable}" -c "assert open(\'out/T1.txt\').read() == \'done\'"')
        rid = self.engine.create_run(self.rfc)
        inputs = []

        async def writer(provider, **kwargs):
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "bulk_worker":
                path = kwargs["workdir"] / "out/T1.txt"
                forbidden = kwargs["workdir"] / "forbidden.txt"
                self.assertFalse(forbidden.exists())
                inputs.append((path.read_text() if path.exists() else None, kwargs["prompt"]))
                if len(inputs) < 3:
                    forbidden.write_text("unwanted")
                    if len(inputs) == 2:
                        path.parent.mkdir(exist_ok=True)
                        path.write_text("partial")
                    self.calls.append("bulk_worker")
                    return CLIResult("ok", 0, "attempt", "", 1, [])
            return await self.provider(provider, **kwargs)

        await self._resume_two_writes(rid, writer)
        self.assertEqual([content for content, _ in inputs], [None, None, "partial"])
        self.assertTrue(all("forbidden.txt" in prompt for _, prompt in inputs[1:]))

    async def test_parked_failed_executor_resumes_takeover_only_once(self):
        rid = self.engine.create_run(self.rfc)

        async def writer(provider, **kwargs):
            role = kwargs["extra_env"]["VIBEBATON_ROLE"]
            if role in ("bulk_worker", "critical_executor"):
                self.calls.append(role)
                file = kwargs["workdir"] / "out/T1.txt"
                if role == "bulk_worker":
                    return CLIResult("error", 1, "", "interrupted", 1, ["offline"])
                self.assertIn("interrupted", kwargs["prompt"])
                file.parent.mkdir(exist_ok=True)
                file.write_text("done")
                return CLIResult("ok", 0, "done", "", 1, [])
            return await self.provider(provider, **kwargs)

        with patch("vibebaton.engine.run_provider_cli", writer):
            self.store.update_phase_limits(rid, PhaseLimits(2, 0, 0, 0))
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
            self.assertEqual(self.store.get_task(rid, "T1")["attempts"], 1)
            self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 0))
            self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)
            self.assertEqual(await self.engine.resume_run(rid), "READY_FOR_FINAL_GATE",
                             (self.calls, self.store.get_task(rid, "T1")["last_error"]))
        self.assertEqual(self.calls[1:3], ["bulk_worker", "critical_executor"])
        self.assertEqual(self.store.get_task(rid, "T1")["attempts"], 2)
        self.assertEqual(self.events(rid, "task_escalated")[0]["reason"], "execution_failed")

    async def test_paused_failed_gate_preserves_user_changes(self):
        task = self.plan["milestones"][0]["tasks"][0]
        task.update(max_self_heal=1, verify_cmd=f'"{sys.executable}" -c "raise SystemExit(1)"')
        rid = self._limited_run(2)
        self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
        output = Path(self.store.get_task(rid, "T1")["worktree_path"]) / "out/T1.txt"
        output.write_text("user edit")
        self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 0))
        self.assertEqual(await self.engine.resume_run(rid), "FAILED")
        self.assertEqual(output.read_text(), "user edit")
        self.assertEqual(self.calls, ["tactical_planner", "bulk_worker"])

    async def test_gate_failure_waits_for_last_reserved_slot(self):
        await self._check_parallel_writers("T1", "mechanical_gate_caught")

    async def test_whitelist_failure_waits_for_last_reserved_slot(self):
        await self._check_parallel_writers("T2", "whitelist_violation")

    async def _check_parallel_writers(self, first, failure):
        tasks = self.plan["milestones"][0]["tasks"]
        tasks[0].update(max_self_heal=1, verify_cmd=f'"{sys.executable}" -c "assert open(\'out/T1.txt\').read() == \'done\'"')
        tasks.append(dict(tasks[0], id="T2", verify_cmd=None))
        rid = self.engine.create_run(self.rfc)
        second, failed = asyncio.Event(), asyncio.Event()
        log = self.store.log_event

        def observe(*args, **kwargs):
            result = log(*args, **kwargs)
            if args[1] == failure:
                failed.set()
            return result

        async def writer(provider, **kwargs):
            if kwargs["extra_env"]["VIBEBATON_ROLE"] != "bulk_worker":
                return await self.provider(provider, **kwargs)
            folder = kwargs["workdir"]
            task = kwargs["extra_env"]["VIBEBATON_TASK_ID"]
            if task == first:
                await asyncio.wait_for(second.wait(), 10)
            else:
                second.set()
                await asyncio.wait_for(failed.wait(), 10)
            if task == "T1":
                (folder / "out").mkdir(exist_ok=True)
                (folder / "out/T1.txt").write_text("partial")
            else:
                (folder / "forbidden.txt").write_text("out of scope")
            return CLIResult("ok", 0, "attempt", "", 1, [])

        self.store.update_phase_limits(rid, PhaseLimits(3, 0, 0, 0))
        with patch("vibebaton.engine.run_provider_cli", writer), patch.object(self.store, "log_event", observe):
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
        self.assertEqual(len(self.events(rid, "task_allocated")), 2)
        self.assertEqual(len(self.events(rid, "phase_task_heal")), 2)
        self.store.update_phase_limits(rid, PhaseLimits(12, 0, 0, 0))
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)
        self.assertEqual(await self.engine.resume_run(rid), "READY_FOR_FINAL_GATE")
        self.assertEqual(self.state(rid)["usage"]["reworks"], 2)

    async def test_cooldown_across_phase_stop_keeps_the_logical_write(self):
        await self._check_cooling_writer("fake")

    async def test_cooling_writer_parks_again_after_gate_failure(self):
        await self._cooling_writer_then_heal(violation=False)

    async def test_cooling_writer_parks_again_after_mixed_whitelist_violation(self):
        await self._cooling_writer_then_heal(violation=True)

    async def _cooling_writer_then_heal(self, *, violation):
        task = self.plan["milestones"][0]["tasks"][0]
        task.update(max_self_heal=1, verify_cmd=f'"{sys.executable}" -c "assert open(\'out/T1.txt\').read() == \'done\'"')
        rid = self.engine.create_run(self.rfc)
        feedback = "forbidden.txt" if violation else "Mechanical verification gate FAILED"
        writes = []

        async def writer(provider, **kwargs):
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "bulk_worker":
                path = kwargs["workdir"] / "out/T1.txt"
                forbidden = kwargs["workdir"] / "forbidden.txt"
                self.assertFalse(forbidden.exists())
                writes.append((path.read_text() if path.exists() else None, kwargs["prompt"]))
                if len(writes) == 1:
                    return CLIResult("rate_limited", 1, "", "cooldown", 1, ["offline"], retry_after_sec=180)
                if len(writes) == 2:
                    path.parent.mkdir(exist_ok=True)
                    path.write_text("partial")
                    if violation:
                        forbidden.write_text("unwanted")
                    return CLIResult("ok", 0, "partial", "", 1, [])
            return await self.provider(provider, **kwargs)

        with patch("vibebaton.engine.run_provider_cli", writer):
            for limit in (2, 3):
                self.store.update_phase_limits(rid, PhaseLimits(limit, 0, 0, 0))
                run = self.engine.execute_run if limit == 2 else self.engine.resume_run
                self.assertEqual(await run(rid), "PAUSED")
                self.assertEqual(self.store.get_task(rid, "T1")["attempts"], 1)
                usage = self.state(rid)["usage"]
                self.assertEqual((usage["invocations"], usage["reworks"]), (limit, 0))
                self._restart()
                self.store.reset_provider_backoff("fake")
            self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 0))
            self.assertEqual(await self.engine.resume_run(rid), "READY_FOR_FINAL_GATE",
                             self.events(rid, "repair_stopped"))
        self.assertEqual([text for text, _ in writes], [None, None, "partial"])
        self.assertIn(feedback, writes[-1][1])
        parked = self.events(rid, "phase_task_heal")
        self.assertEqual([(p["attempt"], p["resume_writer"], p["self_heal_count"]) for p in parked],
                         [(1, True, 0), (1, False, 1)])
        self.assertIn(feedback, parked[-1]["feedback"])
        self.assertEqual(len(self.events(rid, "whitelist_violation" if violation else "mechanical_gate_caught")), 1)
        self.assertEqual(self.store.get_task(rid, "T1")["attempts"], 2)
        self.assertEqual(len(self.events(rid, "task_allocated")), 2)
        usage = self.state(rid)["usage"]
        self.assertEqual((usage["invocations"], usage["reworks"]), (6, 1))

    async def test_fallback_across_phase_stop_keeps_the_logical_write(self):
        self._configure_writer_backup()
        await self._check_cooling_writer("backup")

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

    async def _check_cooling_writer(self, expected):
        rid = self.engine.create_run(self.rfc)

        async def limited(provider, **kwargs):
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "bulk_worker":
                return CLIResult("rate_limited", 1, "", "cooldown", 1, ["offline"], retry_after_sec=10)
            return await self.provider(provider, **kwargs)

        self.store.update_phase_limits(rid, PhaseLimits(2, 0, 0, 0))
        with patch("vibebaton.engine.run_provider_cli", limited):
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
        if expected == "fake":
            self.store.reset_provider_backoff("fake")
        self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 1))
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)

        async def recovered(provider, **kwargs):
            self.store.reset_provider_backoff("fake")
            return await self.provider(provider, **kwargs)

        with patch("vibebaton.engine.run_provider_cli", recovered):
            self.assertEqual(await self.engine.resume_run(rid), "READY_FOR_FINAL_GATE")
        calls = [p["provider"] for p in self.events(rid, "role_invoked") if p["purpose"] == "task_execute"]
        self.assertEqual(calls, ["fake", expected])
        self.assertEqual(self.state(rid)["usage"]["reworks"], 0)
        self.assertEqual(self.store.get_task(rid, "T1")["attempts"], 1)
        self.assertEqual(len(self.events(rid, "task_allocated")), 1)

    async def test_task_repair_gate_pause_resumes_same_round(self):
        await self._paused_repair_gate(dirty=False)

    async def test_task_repair_gate_pause_protects_user_edit(self):
        await self._paused_repair_gate(dirty=True)

    async def test_task_repair_gate_pauses_after_other_writer_settles(self):
        await self._paused_repair_gate(dirty=False, overlap=True)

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

    async def test_expert_repair_consumes_one_rework_and_parks_before_recheck(self):
        rid = self.engine.create_run(self.rfc)
        self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 1))

        async def reject_then_repair(provider, **kwargs):
            call = self.events(rid, "role_invoked")[-1]
            if call["purpose"] == "task_review":
                reply = incomplete_review(kwargs["prompt"], "MAJOR_REWORK")
            elif call["purpose"] == "task_repair":
                (kwargs["workdir"] / "out/T1.txt").write_text("complete")
                reply = repair_reply(call)
            else:
                return await self.provider(provider, **kwargs)
            return CLIResult("ok", 0, json.dumps(reply), "", 1, [])

        with patch("vibebaton.engine.run_provider_cli", reject_then_repair):
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED", self.store.get_run(rid)["summary"])
        self.assertEqual([e["purpose"] for e in self.events(rid, "role_completed")],
                         ["planning", "task_execute", "task_review", "task_repair"])
        self.assertEqual(self.state(rid)["hits"], ["max_reworks"])
        self.assertEqual(self.state(rid)["usage"]["reworks"], 1)
        self.assertTrue(self.events(rid, "task_escalated"))

    async def test_exhausted_daemon_and_approval_cannot_restart(self):
        rid = self._limited_run(1)
        args = ["--repo", str(self.repo), "--run-id", rid]
        for _ in range(2):
            daemon = subprocess.run([sys.executable, "-P", "-m", "vibebaton", "daemon", *args], cwd=self.repo,
                                    env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")),
                                    capture_output=True, timeout=60)
            self.assertEqual(daemon.returncode, 0, daemon.stderr)
            self.assertEqual(self.store.get_run(rid)["status"], "PAUSED")
            self.assertEqual([p["purpose"] for p in self.events(rid, "role_invoked")], ["planning"])
        with patch("vibebaton.engine.diagnosis.auto_diagnose_failed_run") as diagnose:
            self.assertEqual(await self.engine._after_run_failed(rid), "PAUSED")
            diagnose.assert_not_called()
        server = mcp_server.VibeBatonMCPServer(self.repo)
        with patch.object(mcp_server, "_spawn_detached_daemon") as spawn, patch.object(cli, "_spawn_detached_daemon", spawn):
            with self.assertRaises(ActiveRunError):
                server.dispatch_tool("baton_control", dict(run_id=rid, action="resume"))
            result = server.dispatch_tool("baton_resolve", dict(run_id=rid, decision="approve"))
            self.assertIsNone(result["resumed_daemon_pid"])
            cli.main(["resolve", *args, "--decision", "approve", "--resume"])
            spawn.assert_not_called()
        self.assertFalse(self.events(rid, "human_decision"))
        self.assertEqual(self.store.get_run(rid)["status"], "PAUSED")
        self.assertFalse(self.store.has_run_executor(rid))
        self.assertEqual(len(self.events(rid, "role_invoked")), 1)
        attention, = self.events(rid, "human_attention_required")
        self.assertIn("max_invocations", attention["message"])
        self.assertIn("manually", attention["action_hint"])

    async def test_milestone_repair_cooldown_resumes_same_round(self):
        await self._paused_milestone_repair()

    async def test_milestone_repair_cooldown_protects_user_edit(self):
        await self._paused_milestone_repair(dirty=True)

    async def test_milestone_repair_cooldown_allows_authorized_fallback(self):
        await self._milestone_with_backup(auth_failed=False)

    async def test_milestone_repair_cooldown_after_primary_auth_failure(self):
        await self._milestone_with_backup(auth_failed=True)

    async def _milestone_with_backup(self, *, auth_failed=False, charged_error=False):
        self._authorize_fix_backup()
        await self._paused_milestone_repair(expected="backup", auth_failed=auth_failed, charged_error=charged_error)

    async def test_milestone_repair_failed_gate_resumes_after_integration(self):
        await self._paused_milestone_repair(gate=True)

    async def test_milestone_repair_failed_gate_protects_user_edit(self):
        await self._paused_milestone_repair(gate=True, dirty=True)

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

    async def test_mechanical_fix_resumes_cooling_writer(self):
        await self._cooling_mechanical_fix()

    async def test_mechanical_fix_preserves_user_edit_during_cooldown(self):
        await self._cooling_mechanical_fix(dirty=True)

    async def test_mechanical_fix_resumes_with_authorized_backup(self):
        self._authorize_fix_backup()
        await self._cooling_mechanical_fix(expected="backup")

    async def _cooling_mechanical_fix(self, *, dirty=False, expected="fake"):
        milestone = self.plan["milestones"][0]
        milestone["tasks"][0]["reviewer_role"] = None
        milestone["gate_commands"] = [f'"{sys.executable}" -c "open(\'fixed.txt\').close()"']
        rid = self._limited_run(3)
        writes = []

        async def worker(provider, **kwargs):
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "critical_executor":
                writes.append(kwargs["workdir"] / "fixed.txt")
                if len(writes) == 1:
                    return CLIResult("rate_limited", 1, "", "cooldown", 1, ["offline"], retry_after_sec=180)
                self.store.reset_provider_backoff("fake")
            return await self.provider(provider, **kwargs)

        with patch("vibebaton.engine.run_provider_cli", worker):
            self.assertEqual(await self.engine.execute_run(rid), "PAUSED")
            path, = writes
            self.assertEqual(self.state(rid)["usage"]["invocations"], 3)
            if dirty:
                path.write_text("user edit")
            self._restart()
            if expected == "fake":
                self.store.reset_provider_backoff("fake")
            self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 0))
            status = await self.engine.resume_run(rid)
        if dirty:
            self.assertNotEqual(status, "READY_FOR_FINAL_GATE")
            self.assertEqual(path.read_text(), "user edit")
            self.assertEqual(writes, [path])
            self.assertFalse(self.events(rid, "milestone_fix_applied"))
            return
        self.assertEqual(status, "READY_FOR_FINAL_GATE", self.events(rid, "milestone_blocked"))
        calls = [p for p in self.events(rid, "role_completed") if p["purpose"] == "milestone_repair"]
        self.assertEqual([(p["round"], p["attempt"], p["provider"]) for p in calls], [(1, 1, "fake"), (1, 2, expected)])
        self.assertEqual(calls[0]["candidate_id"], calls[1]["candidate_id"])
        self.assertEqual([p["status"] for p in calls], ["rate_limited", "ok"])
        self.assertEqual(len(self.events(rid, "milestone_fix_round")), 1)
        self.assertEqual(len(self.events(rid, "milestone_fix_applied")), 1)
        self.assertEqual([p["passed"] for p in self.events(rid, "gate_receipt") if p["scope"] == "milestone"],
                         [False, True])
        self.assertEqual(self.events(rid, "role_completed")[-1]["purpose"], "milestone_review")
        usage = self.state(rid)["usage"]
        self.assertEqual((usage["invocations"], usage["reworks"]), (5, 1))

    async def test_human_amendment_resumes_cooling_writer(self):
        await self._cooling_amendment(human=True)

    async def test_policy_amendment_uses_backup_after_prior_gate_failure(self):
        self._authorize_fix_backup()
        await self._cooling_amendment(human=False, prior_gate=True)

    async def test_amendment_preserves_user_edit_during_cooldown(self):
        await self._cooling_amendment(human=True, dirty=True)

    async def test_missing_unattended_keeps_legacy_milestone_events(self):
        await self._legacy_milestone_events("")

    async def test_disabled_unattended_keeps_legacy_milestone_events(self):
        await self._legacy_milestone_events("\n[unattended]\nenabled = false\n")

    async def _legacy_milestone_events(self, section):
        from vibebaton.approval_policy import resolve_launch_policy

        self.config.write_text(_format_toml_limits() + section)
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)
        milestone = self.plan["milestones"][0]
        milestone["tasks"][0]["reviewer_role"] = None
        milestone["gate_commands"] = [f'"{sys.executable}" -c "open(\'fixed.txt\').close()"']
        policy = resolve_launch_policy("overnight", "final_gate_only", [])
        rid = self.engine.create_run(self.rfc, approval_policy=policy)

        async def worker(provider, **kwargs):
            call = self.events(rid, "role_invoked")[-1]
            if call.get("purpose") == "milestone_review" and not self.events(rid, "auto_approved"):
                review = json.loads(fx.pass_review(kwargs["prompt"], "Restore the original default"))
                review.update(verdict="PLAN_AMENDMENT", changes_rfc=False)
                return CLIResult("ok", 0, json.dumps(review), "", 1, [])
            if call.get("decision_kind") == "milestone_amendment":
                (kwargs["workdir"] / "out/T1.txt").write_text("restored")
            return await self.provider(provider, **kwargs)

        with patch("vibebaton.engine.run_provider_cli", worker):
            self.assertEqual(await self.engine.execute_run(rid), "READY_FOR_FINAL_GATE")
        # Payloads recorded on 80c9639e. Bind generated IDs to the corresponding round and approval.
        self.assertFalse(self.events(rid, "unattended_snapshot"))
        self.assertEqual(self.events(rid, "milestone_gate_failed"), [{}])
        approval, = self.events(rid, "auto_approved")
        self.assertEqual(approval["decision_kind"], "milestone_amendment")
        rounds = self.events(rid, "milestone_fix_round")
        sent = [p for p in self.events(rid, "role_invoked") if p.get("purpose") == "milestone_repair"]
        done = [p for p in self.events(rid, "role_completed") if p.get("purpose") == "milestone_repair"]
        for n, (kind, item, call, receipt) in enumerate(zip(
            ("gate", "milestone_amendment"), rounds, sent, done, strict=True,
        ), 1):
            self.assertEqual(item, dict(round=n, decision_kind=kind, call_id=call["call_id"]))
            candidate = approval["candidate_id"] if n == 2 else call["candidate_id"]
            expected = dict(item, purpose="milestone_repair", artifact_key=f"milestone_M1_fix_r{n}",
                            role="critical_executor", provider="fake", model="fake-model", attempt=1,
                            cycle=0, candidate_id=candidate, node_kind="milestone", target_id="M1")
            self.assertEqual(call, expected)
            self.assertEqual(receipt, dict(expected, duration_sec=30.0, status="ok", exit_code=0, cost_usd=0.75))

    async def _cooling_amendment(self, *, human, prior_gate=False, dirty=False):
        from vibebaton.approval_policy import resolve_launch_policy
        from vibebaton.review_repair import NodeKey

        milestone = self.plan["milestones"][0]
        milestone["tasks"][0]["reviewer_role"] = None
        if prior_gate:
            milestone["gate_commands"] = [f'"{sys.executable}" -c "open(\'fixed.txt\').close()"']
        policy = resolve_launch_policy("overnight", "smart_guard" if human else "final_gate_only", [])
        rid = self.engine.create_run(self.rfc, approval_policy=policy)
        limit = 4 + int(prior_gate)
        self.store.update_phase_limits(rid, PhaseLimits(limit, 0, 0, 0))
        attempts = []

        async def worker(provider, **kwargs):
            call = self.events(rid, "role_invoked")[-1]
            if call["purpose"] == "milestone_review" and not attempts:
                review = json.loads(fx.pass_review(kwargs["prompt"], "Restore the original default"))
                review.update(verdict="PLAN_AMENDMENT", changes_rfc=False)
                return CLIResult("ok", 0, json.dumps(review), "", 1, [])
            if call["purpose"] == "milestone_repair" and call["round"] == 1 + prior_gate:
                path = kwargs["workdir"] / "out/T1.txt"
                attempts.append((path, kwargs["prompt"]))
                if len(attempts) == 1:
                    return CLIResult("rate_limited", 1, "", "cooldown", 1, ["offline"], retry_after_sec=180)
                self.store.reset_provider_backoff("fake")
                path.write_text("restored")
            return await self.provider(provider, **kwargs)

        with patch("vibebaton.engine.run_provider_cli", worker):
            status = await self.engine.execute_run(rid)
            if human:
                self.assertEqual(status, "WAITING_HUMAN")
                decision, = self.store.list_open_decisions(rid)
                self.assertEqual(decision["decision_kind"], "milestone_amendment")
                self.store.resolve_decision(rid, "approve", "Restore the default", decision_id=decision["decision_id"])
                status = await self.engine.resume_run(rid)
            self.assertEqual(status, "PAUSED")
            self.assertEqual(self.state(rid)["usage"]["invocations"], limit)
            (user_file, _), = attempts
            if dirty:
                user_file.write_text("user edit")
            self._restart()
            if human:
                self.store.reset_provider_backoff("fake")
            self.store.update_phase_limits(rid, PhaseLimits(10, 0, 0, 0))
            status = await self.engine.resume_run(rid)
        approvals = self.events(rid, "human_decision") + self.events(rid, "auto_approved")
        approval, = [p for p in approvals if p["decision_kind"] == "milestone_amendment"]
        self.assertEqual(approval["source"], "human" if human else "policy")
        if dirty:
            self.assertNotEqual(status, "READY_FOR_FINAL_GATE")
            self.assertEqual(user_file.read_text(), "user edit")
            self.assertEqual(len(attempts), 1)
            self.assertFalse(self.events(rid, "milestone_fix_applied"))
            return
        self.assertEqual(status, "READY_FOR_FINAL_GATE", self.events(rid, "milestone_blocked"))
        repairs = [p for p in self.events(rid, "role_completed") if p["purpose"] == "milestone_repair"]
        self.assertEqual([p["decision_kind"] for p in repairs], ["gate"] * prior_gate + ["milestone_amendment"] * 2)
        calls = repairs[-2:]
        self.assertEqual([p["attempt"] for p in calls], [1, 2])
        self.assertEqual([p["provider"] for p in calls], ["fake", "fake" if human else "backup"])
        self.assertEqual([p["status"] for p in calls], ["rate_limited", "ok"])
        for call, (_, prompt) in zip(calls, attempts, strict=True):
            self.assertEqual(call["candidate_id"], approval["candidate_id"])
            self.assertEqual(call["round"], 1 + prior_gate)
            self.assertIn("Restore the original default", prompt)
            if human:
                self.assertIn(approval["note"], prompt)
            self.assertNotIn("Milestone mechanical gate FAILED", prompt)
        self.assertEqual(self.store.get_repair_state(NodeKey(rid, "milestone", "M1")).repairs_used, 1 + prior_gate)
        self.assertEqual(self.events(rid, "role_completed")[-1]["purpose"], "milestone_review")
        usage = self.state(rid)["usage"]
        self.assertEqual((usage["invocations"], usage["reworks"]), (limit + 2, 1 + int(prior_gate)))

    async def test_milestone_fix_and_review_settle_once_across_stops(self):
        self.plan["milestones"][0]["tasks"][0]["reviewer_role"] = None
        self.plan["milestones"][0]["gate_commands"] = ['python -c "open(\'fixed.txt\').close()"']
        rid = self.engine.create_run(self.rfc)
        for limit in (3, 4, 5):
            self.store.update_phase_limits(rid, PhaseLimits(limit, 0, 0, 0))
            execute = self.engine.execute_run if limit == 3 else self.engine.resume_run
            expected = "READY_FOR_FINAL_GATE" if limit == 5 else "PAUSED"
            self.assertEqual(await execute(rid), expected, (self.calls, self.events(rid, "milestone_blocked")))
            self.assertFalse(self.store.has_run_executor(rid))
        self.assertEqual([p["purpose"] for p in self.events(rid, "role_invoked")],
                         ["planning", "task_execute", "milestone_repair", "milestone_review"])
        self.assertEqual(len(self.events(rid, "milestone_fix_applied")), 1)
        owners = {e["call_id"]: e["executor_id"] for e in self.events(rid, "role_invoked")}
        self.assertEqual({e["call_id"]: e["executor_id"] for e in self.events(rid, "role_completed")}, owners)

    def _invoke_planner(self, rid, key="plan"):
        return self.engine._invoke_role(rid, "tactical_planner", "plan", self.repo, key, {})

    async def _interrupt_planner(self, rid, *, cancel_run):
        entered = asyncio.Event()

        async def blocked(*args, **kwargs):
            entered.set()
            await asyncio.Future()

        with patch("vibebaton.engine.invoke_provider", blocked):
            task = asyncio.create_task(self.engine.execute_run(rid) if cancel_run else self._invoke_planner(rid))
            await asyncio.wait_for(entered.wait(), 10)
            self.assertEqual(self.state(rid)["pending"], 1)
            if cancel_run:
                self.assertEqual(self.store.get_run(rid)["status"], "PLANNING")
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            else:
                self.store.pause_run(rid)
                self.assertTrue(await self.engine._stop_if_paused(self.store.get_run(rid), [task]))
        self.assertTrue(task.cancelled())
        self.assertEqual(self.state(rid)["pending"], 0)
        self.assertEqual(self.state(rid)["usage"]["invocations"], 1)
        completion, = self.events(rid, "role_completed")
        self.assertEqual(completion["call_id"], self.events(rid, "role_invoked")[0]["call_id"])
        self.assertEqual(completion["status"], "error")
        self.assertEqual(completion["failure_kind"], "interrupted")

    async def test_cancelled_planning_releases_the_executor_and_preserves_one_charge(self):
        rid = self._limited_run(8)
        await self._interrupt_planner(rid, cancel_run=True)
        self.assertFalse(self.store.has_run_executor(rid))
        self.assertEqual(self.store.get_run(rid)["status"], "PAUSED")
        self.store.resume_run(rid, manual_request="Continue after interruption")
        self.assertEqual(self.store.get_run(rid)["status"], "RUNNING")

    async def test_pause_during_provider_settles_once_and_allows_resume_after_raise(self):
        rid = self._limited_run(1)
        await self._interrupt_planner(rid, cancel_run=False)
        self.assertEqual(len(self.events(rid, "limit_reached")), 1)
        self.store.update_phase_limits(rid, PhaseLimits(2, 0, 0, 0))
        self.store.resume_run(rid)
        self.assertEqual(self.state(rid)["pending"], 0)

    async def test_execute_run_recovers_rolled_back_completion(self):
        await self._rollback_planner_receipt("role_completed")

    async def test_execute_run_recovers_rolled_back_limit_pause(self):
        await self._rollback_planner_receipt("limit_reached")

    async def test_rolled_back_completion_leaves_independent_diagnosis_pending(self):
        await self._rollback_planner_receipt("role_completed", overlap=True)

    async def test_cost_only_stop_survives_two_completion_rollbacks(self):
        await self._rollback_planner_receipt("role_completed", failures=2)

    async def test_cost_only_stop_survives_two_pause_rollbacks(self):
        await self._rollback_planner_receipt("limit_reached", failures=2)

    async def test_three_completion_rollbacks_preserve_independent_diagnosis(self):
        await self._rollback_planner_receipt("role_completed", failures=3, overlap=True)

    async def _rollback_planner_receipt(self, fail_at, *, overlap=False, failures=1):
        import sqlite3

        rid = self.engine.create_run(self.rfc)
        cost = 2.5 if failures > 1 else 0.75
        limits = PhaseLimits(0, 0, 0.75, 0) if overlap else PhaseLimits(1, 0, 0, 0)
        self.store.update_phase_limits(rid, PhaseLimits(0, 0, 1, 0) if failures > 1 else limits)
        record = self.store._log_event_in_conn
        injected = 0
        diagnostic = None

        def fail_before_commit(conn, run_id, kind, **kwargs):
            nonlocal injected
            event = record(conn, run_id, kind, **kwargs)
            if kind == fail_at and injected < failures:
                injected += 1
                raise sqlite3.OperationalError("injected write failure before commit")
            return event

        async def planner(provider, **kwargs):
            nonlocal diagnostic
            if overlap:
                # Recreate a still-live reservation from an earlier version that permitted overlap.
                diagnostic = dict(call_id="manual", purpose="diagnosis", role="failure_diagnostician",
                                  provider="fake", model="model", artifact_key="manual")
                self.store.log_event(rid, "role_invoked", payload=diagnostic)
            return replace(await self.provider(provider, **kwargs), cost_usd=cost)

        with (patch.object(self.store, "_log_event_in_conn", fail_before_commit),
              patch("vibebaton.engine.run_provider_cli", planner)):
            status = await self.engine.execute_run(rid)
        self.assertEqual(injected, failures)
        self.store = StateStore(self.store.db_path, workspace=self.repo)
        self.assertFalse(self.store.has_run_executor(rid))
        state = self.state(rid)
        usage = state["usage"]
        self.assertEqual((status, state["pending"], usage["reported_cost_usd"], usage["model_minutes"]),
                         ("PAUSED", int(overlap), cost, 0.5))
        self.assertEqual(usage["coverage"]["reported"], 1)
        self.assertEqual(usage["coverage"]["completed"], 1)
        if failures > 1:
            self.assertEqual(state["settled_hits"], ["max_reported_cost_usd"])
        self.assertEqual(usage["invocations"], 1 + overlap)
        self.assertEqual(self.calls, ["tactical_planner"])
        receipt, = self.events(rid, "role_completed")
        self.assertEqual(receipt["call_id"], self.events(rid, "role_invoked")[0]["call_id"])
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(len(self.events(rid, "limit_reached")), 1)
        if overlap:
            self.store.log_event(rid, "role_completed", payload=dict(diagnostic, status="ok", cost_usd=1, duration_sec=15))
            self.assertEqual(self.state(rid)["usage"]["reported_cost_usd"], cost + 1)
        self.assertEqual(self.state(rid)["pending"], 0)
        self.store.update_phase_limits(rid, PhaseLimits(10, 0, 10, 0))
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)
        self.assertEqual(await self.engine.resume_run(rid), "READY_FOR_FINAL_GATE")
        self.assertEqual([r["call_id"] for r in self.events(rid, "role_completed")].count(receipt["call_id"]), 1)

    async def test_provider_exception_propagates_after_settlement(self):
        rid = self.engine.create_run(self.rfc)
        with patch("vibebaton.engine.invoke_provider", side_effect=RuntimeError("provider disconnected")):
            with self.assertRaisesRegex(RuntimeError, "provider disconnected"):
                await self._invoke_planner(rid)
        state = self.state(rid)
        self.assertEqual(state["pending"], 0)
        self.assertEqual(state["usage"]["invocations"], 1)
        self.assertIsNone(state["usage"]["reported_cost_usd"])
        self.assertEqual(len(self.events(rid, "role_completed")), 1)

    async def test_unreadable_cli_output_keeps_only_started_call_usage(self):
        from tests.test_unattended_diagnosis import unreadable_cli_output

        rid = self._limited_run(2)
        with (patch("vibebaton.engine.run_provider_cli", unreadable_cli_output),
              patch("vibebaton.cli_runner.run_provider_cli", unreadable_cli_output)):
            # First read fails after the CLI exits. The same directory blocks launch on retry.
            for _ in range(2):
                with self.assertRaises(OSError):
                    await self._invoke_planner(rid)
        receipts = self.events(rid, "role_completed")
        self.assertEqual([r["failure_kind"] for r in receipts], ["interrupted", "startup_error"])
        self.assertEqual([r.get("cost_usd") for r in receipts], [2.5, None])
        self.assertEqual([r.get("prompt_tokens") for r in receipts], [12, None])
        self.assertEqual(self.state(rid)["usage"]["invocations"], 1)

    async def test_cancelled_cli_keeps_reported_amount_and_blocks_extra_dispatch(self):
        from tests.test_unattended_diagnosis import cancelled_cli

        rid = self.engine.create_run(self.rfc)
        self.store.update_phase_limits(rid, PhaseLimits(0, 0, 1, 0))

        for cost in (None, 0, 2.5):
            stdout = json.dumps(dict(type="result", subtype="success", result="private text",
                                     usage={"input_tokens": 12}, total_cost_usd=cost))
            if cost is None:
                stdout = stdout[:-1]
            executor = cancelled_cli(stdout)
            with patch("vibebaton.engine.run_provider_cli", executor), patch("vibebaton.cli_runner.run_provider_cli", executor):
                with self.assertRaisesRegex(asyncio.CancelledError, "after stdout"):
                    await asyncio.create_task(self._invoke_planner(rid))
            receipt = self.events(rid, "role_completed")[-1]
            self.assertEqual(receipt["failure_kind"], "interrupted")
            self.assertNotIn("private text", json.dumps(receipt))
            self.assertEqual(receipt.get("cost_usd"), cost)
            self.assertEqual(receipt.get("prompt_tokens"), 12 if cost is not None else None)
            self.assertEqual(self.state(rid)["pending"], 0)
        with self.assertRaises(RunLimitPause):
            await self._invoke_planner(rid)
        self.assertEqual(self.state(rid)["hits"], ["max_reported_cost_usd"])
        self.assertEqual(len(self.events(rid, "role_invoked")), 3)

    async def test_pending_last_slot_refunded_to_waiter(self):
        rid = self._limited_run(1)

        async def provider(*args, **kwargs):
            if len(self.events(rid, "role_invoked")) == 1:
                await asyncio.sleep(0.05)
                self.assertFalse(self.events(rid, "limit_reached"))
                return CLIResult("error", 127, "", "missing", 0, [], failure_kind="startup_error")
            return CLIResult("ok", 0, "plan", "", 10, [])

        with patch("vibebaton.engine.run_provider_cli", provider):
            await asyncio.gather(*(self._invoke_planner(rid, key) for key in ("first", "second")))
        self.assertEqual([p["status"] for p in self.events(rid, "role_completed")], ["error", "ok"])
        self.assertEqual(self.state(rid)["usage"]["invocations"], 1)
        self.assertEqual(len(self.events(rid, "limit_reached")), 1)

    def _http_planning_run(self, marked):
        if not marked:
            self.config.write_text(_format_toml_limits())
            self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)
        rid = self.engine.create_run(self.rfc)
        self.assertEqual(self.store.unattended_snapshot(rid) is not None, marked)
        if marked:
            self.store.update_phase_limits(rid, PhaseLimits(0, 0, 1, 0))
        return rid, self.engine.cfg.providers["fake"], "planning" if marked else None

    async def _http_planner(self, rid, provider, model="test"):
        return await self.engine._dispatch_provider(
            rid, self.engine.cfg, "tactical_planner", provider, model, "plan", self.repo, "planning", record_role=True,
        )

    async def test_cancelled_http_keeps_only_already_delivered_metered_usage(self):
        await self._interrupted_http_receipts(timeout=False)

    async def test_timed_out_http_keeps_only_already_delivered_metered_usage(self):
        await self._interrupted_http_receipts(timeout=True)

    async def _interrupted_http_receipts(self, *, timeout):
        from tests.test_unattended_diagnosis import http_transport
        from vibebaton import http_provider

        rid = self.engine.create_run(self.rfc)
        self.store.update_phase_limits(rid, PhaseLimits(0, 0, 7, 0))
        provider = self.engine.cfg.providers["fake"]
        loop = asyncio.get_running_loop()
        submit = loop.run_in_executor

        def cancel_on_delivery(*args):
            reply = submit(*args)
            reply.add_done_callback(lambda done: request.cancel("after body"))
            return reply

        def expire_on_delivery(pool, call, *args):
            # Deliver the result, then expire the real timeout before the coroutine resumes.
            reply = loop.create_future()
            loop.call_soon(reply.set_result, call(*args))
            deadline.reschedule(loop.time())
            return reply

        chat = "chat/completions"
        cases = [(chat, "zero", 0), (chat, "absent", None), (chat, "ambiguous", None), (chat, "invalid", None),
                 (chat, "truncated", None), (chat, "unpriced", None), (chat, "text", 2.5),
                 ("messages", "refusal", 2.5), ("responses", "refusal", 2.5)]
        for count, (protocol, mode, cost) in enumerate(cases, 1):
            scenario = "text" if mode in ("truncated", "unpriced") else mode
            with self.subTest(mode=mode, protocol=protocol), http_transport(self, provider, scenario, protocol) as model:
                if mode == "truncated":
                    send = http_provider._post_chat_completions_with_headers
                    send.return_value = (200, {}, send.return_value[2][:-1])
                if mode == "unpriced":
                    model = "offline-model-without-pricing"
                if timeout:
                    deadline = asyncio.timeout(30)
                    with (patch.object(loop, "run_in_executor", expire_on_delivery),
                          patch.object(asyncio, "timeout", return_value=deadline),
                          patch.object(provider, "hard_timeout_sec", 30)):
                        result = await self._http_planner(rid, provider, model)
                    self.assertTrue(deadline.expired())
                    self.assertEqual((result.status, result.stderr), ("timeout", "HTTP request timed out after 30s"))
                else:
                    with patch.object(loop, "run_in_executor", cancel_on_delivery):
                        request = asyncio.create_task(self._http_planner(rid, provider, model))
                        with self.assertRaisesRegex(asyncio.CancelledError, "after body"):
                            await request
                receipts = self.events(rid, "role_completed")
                self.assertEqual(len(receipts), count)
                receipt = receipts[-1]
                self.assertEqual(receipt["call_id"], self.events(rid, "role_invoked")[-1]["call_id"])
                if timeout:
                    self.assertEqual(receipt["status"], "timeout")
                else:
                    self.assertEqual(receipt["failure_kind"], "interrupted")
                tokens = (400000, 50000) if cost or mode == "unpriced" else (0, 0)
                self.assertEqual((receipt.get("prompt_tokens", 0), receipt.get("completion_tokens", 0)), tokens)
                self.assertEqual(receipt.get("cost_usd"), cost)
        state = self.state(rid)
        self.assertEqual((state["pending"], state["usage"]["invocations"]), (0, len(cases)))
        self.assertEqual(state["usage"]["reported_cost_usd"], 7.5)
        self.assertEqual(state["hits"], ["max_reported_cost_usd"])

    async def test_cancelled_http_does_not_wait_for_or_count_a_later_response(self):
        from tests.test_unattended_diagnosis import http_transport
        from vibebaton import http_provider

        rid, provider, _ = self._http_planning_run(True)
        loop = asyncio.get_running_loop()
        release, returned = threading.Event(), asyncio.Event()

        def late(*args):
            loop.call_soon_threadsafe(request.cancel, "before body")
            self.assertTrue(release.wait(5))
            loop.call_soon_threadsafe(returned.set)
            return send.return_value

        with http_transport(self, provider, "text", "chat/completions") as model:
            send = http_provider._post_chat_completions_with_headers
            send.side_effect = late
            request = asyncio.create_task(self._http_planner(rid, provider, model))
            try:
                with self.assertRaisesRegex(asyncio.CancelledError, "before body"):
                    await request
                self.assertEqual(self.state(rid)["pending"], 0)
            finally:
                release.set()
            await asyncio.wait_for(returned.wait(), 5)
        receipt, = self.events(rid, "role_completed")
        self.assertNotIn("cost_usd", receipt)
        self.assertNotIn("prompt_tokens", receipt)
        self.assertEqual(self.state(rid)["usage"]["invocations"], 1)

    async def test_http_preflight_planning_and_panel_reuse_only_slot(self):
        from tests.test_unattended_diagnosis import HTTP_LOCAL_ERRORS, http_transport, rejected_http

        rid = self._limited_run(1, mode="panel")
        cfg = self.engine.cfg
        provider = cfg.providers["fake"]
        for scenario in HTTP_LOCAL_ERRORS:
            with self.subTest(scenario=scenario), rejected_http(self, self.store, rid, provider, "planning", scenario):
                self.assertEqual((await self._http_planner(rid, provider)).status, "error")
            with self.subTest(scenario=scenario), rejected_http(self, self.store, rid, provider, "panel", scenario):
                result = await self.engine._invoke_panel_provider(
                    rid, provider="fake", model="test", prompt="read", artifact_key="panel_member",
                    fallback=[], cwd=self.repo, panel_cfg=cfg,
                )
                self.assertEqual(result.status, "error")
        self.assertEqual(self.state(rid)["usage"]["coverage"], dict(reported=0, completed=0, rate=None))
        with http_transport(self, provider, "text", "chat/completions"):
            self.assertEqual((await self._http_planner(rid, provider)).status, "ok")
        self.assertEqual(self.state(rid)["usage"]["invocations"], 1)
        self.assertEqual(self.state(rid)["hits"], ["max_invocations"])

    async def test_http_preflight_review_refunds_only_slot(self):
        from tests.test_unattended_diagnosis import HTTP_LOCAL_ERRORS, http_transport, rejected_http
        from vibebaton.engine import _ReviewCall
        from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec

        rid = self._limited_run(1)
        node = replace(fx.TASK, run_id=rid)
        self.store.register_plan(rid, PlanDAG("1", "small", [
            MilestoneSpec("M1", "Example", tasks=[TaskSpec(node.target_id, "Task")]),
        ]))
        workdir = self.repo.parent / "review"
        self.git("worktree", "add", "--detach", str(workdir), "HEAD")
        self.addCleanup(self.git, "worktree", "remove", str(workdir))
        head, tree = self.git("rev-parse", "HEAD", "HEAD^{tree}").splitlines()
        state = fx.awaiting_review(node=node)
        candidate = replace(state.candidate, candidate_sha=head, tree_sha=tree)
        request = replace(state.pending.request, candidate=candidate)
        state = replace(state, candidate=candidate, pending=fx.Pending("review", request),
                        gate_suite=replace(state.gate_suite, candidate=candidate))
        self.store.commit_repair(node, state, expected_revision=None, request_id=None, operation_id="start")
        cfg = self.engine.cfg
        provider = cfg.providers["fake"]

        async def review():
            call = _ReviewCall(request, "task_review", "review.md", "review", "a" * 64,
                               ("fake:test",), self.engine._review_history(request))
            return await self.engine._dispatch_provider(
                rid, cfg, "micro_orchestrator", provider, "test", "review", workdir, "review",
                record_role=True, task_id=node.target_id, milestone_id="M1", review_call=call,
            )

        for scenario in HTTP_LOCAL_ERRORS:
            with self.subTest(scenario=scenario), rejected_http(self, self.store, rid, provider, "task_review", scenario):
                self.assertEqual((await review()).status, "error")
        self.assertEqual(self.state(rid)["usage"]["invocations"], 0)
        with http_transport(self, provider, "text", "chat/completions"):
            self.assertEqual((await review()).status, "ok")
        self.assertEqual(self.state(rid)["hits"], ["max_invocations"])

    async def test_http_preflight_identical_value_error_after_send_still_counts(self):
        import http.client as client
        import socket
        import urllib.request as request

        rid = self._limited_run(1)
        provider = self.engine.cfg.providers["fake"]
        writer, reader = socket.socketpair()
        reader.settimeout(1)
        error = ValueError("Invalid header value b'Bearer offline-key\\n'")
        with (
            writer, reader,
            patch.multiple(provider, type="http", base_url="https://example.invalid/v1", api_key_env="VB_TEST_HTTP_KEY"),
            patch.dict(os.environ, VB_TEST_HTTP_KEY="offline-key"),
            patch.object(request, "_opener", request.build_opener(request.ProxyHandler({}))),
            patch.object(client.HTTPSConnection, "connect", lambda conn: setattr(conn, "sock", writer)),
            patch.object(client.HTTPConnection, "getresponse", side_effect=error),
        ):
            result = await self._http_planner(rid, provider)
            self.assertIn(b"POST /v1/chat/completions", reader.recv(8192))
        self.assertEqual(result.status, "error")
        self.assertIn("Invalid header value", result.stderr)
        self.assertEqual(self.state(rid)["usage"]["coverage"], dict(reported=0, completed=1, rate=0.0))
        self.assertEqual(self.state(rid)["hits"], ["max_invocations"])
        self.assertEqual(self.store.get_run(rid)["status"], "PAUSED")

    async def test_unmarked_http_preflight_planning_keeps_legacy_receipts(self):
        from tests.test_unattended_diagnosis import HTTP_LOCAL_ERRORS, rejected_http

        rid, provider, purpose = self._http_planning_run(marked=False)
        for scenario in HTTP_LOCAL_ERRORS:
            with self.subTest(scenario=scenario), rejected_http(self, self.store, rid, provider, purpose, scenario):
                result = await self._http_planner(rid, provider)
                self.assertEqual((result.status, result.exit_code), ("error", 1))
                self.assertIn("HTTP request failed", result.stderr)

    async def test_http_preflight_refunds_both_paths_but_sent_errors_still_count(self):
        from vibebaton import diagnosis, http_provider

        rid = self._limited_run(1)
        cfg = self.engine.cfg
        provider = replace(cfg.providers["fake"], type="http", base_url="https://example.invalid/v1")

        async def planning(p):
            return await self.engine._dispatch_provider(
                rid, cfg, "tactical_planner", p, "model", "plan", self.repo, "planning", record_role=True,
            )

        async def diagnostic(p):
            from vibebaton.schemas import RunStatus
            self.store.update_run_status(rid, RunStatus.FAILED)
            return await diagnosis._invoke_metered(self.store, cfg, rid, self.repo, p, "model", "check", self.repo,
                                                    "diagnostic", credentials_path=None, cli_executor=None)

        with (
            patch.object(http_provider, "resolve_http_api_key") as key,
            patch.object(http_provider, "_post_chat_completions_with_headers", side_effect=OSError("lost")) as send,
        ):
            for invoke in (planning, diagnostic):
                key.return_value = None
                self.assertEqual((await invoke(provider)).status, "error")
                key.return_value = "fixture"
                self.assertEqual((await invoke(replace(provider, base_url="invalid"))).status, "error")
                send.assert_not_called()
                self.assertEqual(self.state(rid)["usage"]["invocations"], 0)
                self.assertEqual(self.state(rid)["usage"]["coverage"]["completed"], 0)
                self.assertFalse(self.events(rid, "limit_reached"))
            self.store.retry_failed_run(rid, resume_message="Retry after local rejection")
            self.assertEqual((await planning(provider)).status, "error")
            send.assert_called_once()
            self.assertEqual(self.state(rid)["usage"]["invocations"], 1)
            self.assertEqual(len(self.events(rid, "limit_reached")), 1)

    async def test_planner_nonstart_and_fallback(self):
        rid = self.engine.create_run(self.rfc)
        unavailable = CLIResult("error", 127, "", "missing", 2, [], failure_kind="startup_error")
        ok = CLIResult("ok", 0, "plan", "", 10, [], cost_usd=45)
        with patch("vibebaton.engine.run_provider_cli", side_effect=[unavailable, ok]):
            await self.engine._invoke_role(rid, "tactical_planner", "plan", self.repo, "plan_attempt_1", {},
                                           preferred=["fake:preferred"])
        self.assertEqual(len(self.events(rid, "role_invoked")), 2)
        usage = self.state(rid)["usage"]
        self.assertEqual((usage["invocations"], usage["model_duration_sec"], usage["reworks"]), (1, 10, 0))
        warning, = self.events(rid, "human_attention_required")
        self.assertEqual(warning["category"], "limit_warning")
        self.assertFalse(self.state(rid)["hits"])

    async def test_task_repair_cooldown_resumes_same_round(self):
        await self._paused_repair_gate(dirty=False, cooldown="fake")

    async def test_task_repair_cooldown_protects_user_edit(self):
        await self._paused_repair_gate(dirty=True, cooldown="fake")

    async def test_task_repair_cooldown_allows_authorized_fallback(self):
        await self._repair_with_backup()

    async def test_task_repair_cooldown_after_primary_nonstart(self):
        await self._repair_with_backup("startup_error")

    async def test_task_repair_cooldown_after_primary_auth_failure(self):
        await self._repair_with_backup("auth_failed")

    async def _repair_with_backup(self, primary_failure=None, *, charged_error=False):
        self._authorize_fix_backup("bulk_worker")
        await self._paused_repair_gate(dirty=False, cooldown="backup", primary_failure=primary_failure,
                                       charged_error=charged_error)

    @staticmethod
    def _repair_failure_at_limit(charged_error):
        if charged_error:
            return CLIResult("error", 1, "", "provider failed", 1, ["offline"], cost_usd=0.3)
        return CLIResult("rate_limited", 1, "", "cooldown", 1, ["offline"], retry_after_sec=180)

    async def test_task_repair_error_at_limit_uses_authorized_backup(self):
        await self._repair_with_backup(charged_error=True)

    async def test_milestone_repair_error_at_limit_uses_authorized_backup(self):
        await self._milestone_with_backup(charged_error=True)

    async def test_http_planning_refusals(self):
        from tests.test_unattended_diagnosis import HTTP_REFUSALS

        await self._http_planning_replies(HTTP_REFUSALS)

    async def test_http_planning_text(self):
        await self._http_planning_replies(("text",))

    async def test_http_planning_missing_text(self):
        await self._http_planning_replies(("missing",))

    async def test_http_planning_messages_missing_text(self):
        await self._http_planning_replies(("missing",), protocol="messages")

    async def test_http_planning_responses_missing_text(self):
        await self._http_planning_replies(("missing",), protocol="responses")

    async def test_http_planning_responses_text(self):
        await self._http_planning_replies(("text",), protocol="responses")

    async def test_http_planning_responses_split_json(self):
        await self._http_planning_replies(("split_json",), protocol="responses")

    async def test_http_planning_responses_refusal(self):
        await self._http_planning_replies(("refusal",), protocol="responses")

    async def test_http_review_responses_retains_only_final_message(self):
        from tests.test_unattended_diagnosis import http_transport, response_parts
        from vibebaton.cli_runner import invoke_provider
        from vibebaton.unattended_meter import invoke_with_receipt

        provider = self.engine.cfg.providers["fake"]
        with http_transport(self, provider, "split_json", "responses") as model:
            result = await invoke_with_receipt(
                invoke_provider, provider, True, model=model, effort=None, prompt="review",
                cwd=self.repo, output_file=None, review_startup=True,
            )
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.text, response_parts("split_json")[-1])
        self.assertEqual((result.prompt_tokens, result.completion_tokens, result.cost_usd), (400000, 50000, 2.5))

    async def test_unmarked_http_planning_refusal(self):
        await self._http_planning_replies(("refusal",), marked=False)

    async def _http_planning_replies(self, scenarios, *, protocol="chat/completions", marked=True):
        from tests.test_failure_diagnosis import verdict
        from tests.test_unattended_diagnosis import HTTP_TEXT, http_reply

        rid, provider, purpose = self._http_planning_run(marked)
        for scenario in scenarios:
            with self.subTest(scenario=scenario), http_reply(
                self, self.store, rid, provider, purpose, scenario, protocol,
            ) as model:
                result = await self._http_planner(rid, provider, model)
                self.assertEqual(result.status, "ok" if scenario in HTTP_TEXT else "error")
                if scenario in HTTP_TEXT:
                    self.assertEqual(result.text, verdict())

    async def test_http_planning_output_directory_failure(self):
        await self._failed_http_planning_output("mkdir")

    async def test_http_planning_output_write_failure(self):
        await self._failed_http_planning_output("write_bytes")

    async def test_unmarked_http_planning_keeps_legacy_output_failure(self):
        await self._failed_http_planning_output("write_bytes", marked=False)

    async def _failed_http_planning_output(self, operation, *, marked=True):
        from tests.test_unattended_diagnosis import http_output_failure

        rid, provider, purpose = self._http_planning_run(marked)
        for cost in ((None, 0, 2.5) if marked else (2.5,)):
            with self.subTest(cost=cost), http_output_failure(self, self.store, rid, provider, purpose, operation, cost):
                result = await self._http_planner(rid, provider)
                self.assertEqual(result.status, "error")
                self.assertIn("Could not write output file", result.stderr)

    async def test_first_write_retries_rolled_back_task_update(self):
        await self._rollback_task_allocation("_update_task_in_conn", attempt=1)

    async def test_first_write_retries_rolled_back_allocation_event(self):
        await self._rollback_task_allocation("_log_event_in_conn", attempt=1)

    async def test_gate_heal_retries_rolled_back_task_update(self):
        await self._rollback_task_allocation("_update_task_in_conn", attempt=2)

    async def test_gate_heal_retries_rolled_back_allocation_event(self):
        await self._rollback_task_allocation("_log_event_in_conn", attempt=2)

    async def _rollback_task_allocation(self, method, *, attempt):
        import sqlite3

        task = self.plan["milestones"][0]["tasks"][0]
        task.update(max_self_heal=1, verify_cmd=f'"{sys.executable}" -c "assert open(\'out/T1.txt\').read() == \'done\'"')
        rid = self.engine.create_run(self.rfc)
        expected_calls = attempt + 3  # Planner, writers, task and milestone reviewers.
        self.store.update_phase_limits(rid, PhaseLimits(expected_calls + 1, 0, 0, 2))
        original = getattr(self.store, method)
        snapshots = []
        writes = []

        def fail_once(conn, run_id, key, **fields):
            result = original(conn, run_id, key, **fields)
            if (key == "task_allocated" or (key == "T1" and "attempts" in fields)) and len(writes) == attempt - 1:
                # A different connection must see none of this allocation, even on retry.
                snapshots.append((self.store.get_task(rid, "T1")["attempts"],
                                  len(self.events(rid, "task_allocated")), len(self.events(rid, "role_invoked"))))
                if len(snapshots) == 1:
                    raise sqlite3.OperationalError("injected allocation rollback")
            return result

        async def writer(provider, **kwargs):
            if kwargs["extra_env"]["VIBEBATON_ROLE"] != "bulk_worker":
                return await self.provider(provider, **kwargs)
            path = kwargs["workdir"] / "out/T1.txt"
            writes.append((path.read_text() if path.exists() else None, kwargs["prompt"]))
            result = await self.provider(provider, **kwargs)
            if attempt == 2 and len(writes) == 1:
                path.write_text("partial")
            return result

        with patch.object(self.store, method, fail_once), patch("vibebaton.engine.run_provider_cli", writer):
            status = await self.engine.execute_run(rid)
        self.assertEqual(snapshots, [(attempt - 1, attempt - 1, attempt)] * 2)
        self.assertEqual(status, "READY_FOR_FINAL_GATE", self.store.get_run(rid)["summary"])
        self.assertEqual([text for text, _ in writes], [None, "partial"][:attempt])
        if attempt == 2:
            self.assertIn("Mechanical verification gate FAILED", writes[-1][1])
        self.assertEqual(self.store.get_task(rid, "T1")["attempts"], attempt)
        self.assertEqual(len(self.events(rid, "task_allocated")), attempt)
        self.assertEqual(len(self.calls), expected_calls)
        self.assertFalse(self.events(rid, "limit_reached"))
        state = self.state(rid)
        usage = state["usage"]
        self.assertEqual((state["pending"], usage["invocations"], usage["reworks"]), (0, expected_calls, attempt - 1))
        self.assertEqual((usage["coverage"]["reported"], usage["coverage"]["completed"]), (expected_calls, expected_calls))

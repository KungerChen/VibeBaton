"""Phase 33 §5. Exercise real executor locks and dispatches with an offline CLI."""
import asyncio
import json
import multiprocessing
import os
import subprocess
import sys
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests._unattended_dispatch_support import (
    DispatchTestBase,
    compete,
    incomplete_review,
    repair_reply,
)
from tests.test_limit_circuit_breaker import _format_toml_limits
from vibebaton import cli, mcp_server
from vibebaton.cli_runner import CLIResult
from vibebaton.config import FallbackTarget, HotReloadConfig
from vibebaton.db import ActiveRunError, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.unattended import PhaseLimits


class DispatchTests(DispatchTestBase, unittest.IsolatedAsyncioTestCase):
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

    async def test_milestone_repair_failed_gate_resumes_after_integration(self):
        await self._paused_milestone_repair(gate=True)

    async def test_milestone_repair_failed_gate_protects_user_edit(self):
        await self._paused_milestone_repair(gate=True, dirty=True)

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


if __name__ == "__main__":
    unittest.main()

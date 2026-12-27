"""Unattended dispatch tests split from test_unattended_dispatch."""
import asyncio
import json
import os
import sys
import threading
import unittest
from dataclasses import replace
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests._unattended_dispatch_support import DispatchTestBase
from tests.test_limit_circuit_breaker import _format_toml_limits
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunLimitPause
from vibebaton.unattended import PhaseLimits


class DispatchMoreTests(DispatchTestBase, unittest.IsolatedAsyncioTestCase):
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


if __name__ == "__main__":
    unittest.main()

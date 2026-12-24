"""M2-T05 · 20261215-194500-review-calls. Offline examples for the M2 review adapter."""
import asyncio
import hashlib
import json
import sys
from dataclasses import replace
from unittest.mock import patch

from tests.repair_fixtures import TASK, V1_RUN, awaiting_review
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton import review_separation as rs
from vibebaton.cli_runner import CLIResult, run_provider_cli
from vibebaton.config import FallbackTarget, ProviderConfig, RoleConfig
from vibebaton.db import StateStore
from vibebaton.engine import _ProviderAuthExpired, _ProviderQuotaExhausted, _ReviewerUnavailable
from vibebaton.review_repair import ReviewDispatch
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunLimitPause, RunStatus, SchemaValidationError, TaskSpec


def result(status="ok", text="raw response", **kw):
    return CLIResult(status, int(status != "ok"), text, "", 60, [], **kw)


class ReviewCalls(EngineHarness):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(self.engine, "_review_workspace", return_value="## main"))
        self.store.create_run(self.repo, self.rfc_path, run_id="v1")
        self.store.register_plan("v1", PlanDAG("1", "small", [
            MilestoneSpec("M1", "Example", tasks=[TaskSpec(TASK.target_id, "Task")]),
        ]))
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", (json.dumps(V1_RUN),))
        self.state = awaiting_review()
        self.store.commit_repair(TASK, self.state, expected_revision=None, operation_id="start", request_id=None)
        self.request = self.state.pending.request
        self.cfg = self.engine.cfg
        for name in ("main", "backup"):
            self.cfg.providers[name] = ProviderConfig(name, command=[sys.executable, "-c", "print(42)", "{model}"])
        self.role = RoleConfig("milestone_reviewer", "main", "model", "old.md", [
            FallbackTarget("removed", "unused"), FallbackTarget("backup", "second"),
        ])
        self.cfg.roles[self.role.name] = self.role
        (self.repo / "old.md").write_text("LEGACY", encoding="utf-8")
        self.templates = self.repo / "prompts"
        self.templates.mkdir()
        (self.templates / "repair_v1_task_review.md").write_text("TASK V1", encoding="utf-8")

    async def call(self, request=None, **kw):
        self.git["resolve_ref_sha"].return_value = (request or self.request).candidate.candidate_sha
        return await self.engine._invoke_review_call(
            request=request or self.request, reviewer_role=self.role.name, prompt="candidate",
            workdir=self.repo, artifact_key="T_review_1" + "../" * 200, overrides=kw.pop("overrides", {}), cfg=self.cfg, **kw,
        )

    def events(self, kind="role_completed"):
        return [json.loads(e["payload_json"]) for e in self.store.get_events("v1", limit=-1) if e["kind"] == kind]

    def next_request(self):
        """Independent probes must never reuse a completed or interrupted request."""
        number = self.state.revision + 2
        fresh = awaiting_review(number, self.state)
        self.state = self.store.commit_repair(
            TASK, ReviewDispatch(fresh.pending.request, fresh.gate_suite), expected_revision=self.state.revision,
            operation_id=f"next-{number}", request_id=self.request.review_id,
        )
        self.request = self.state.pending.request

    def correct(self):
        corrected = replace(self.request, correction=1)
        self.store.commit_repair(TASK, ReviewDispatch(corrected, self.state.gate_suite),
                                 expected_revision=0, operation_id="correct", request_id=self.request.review_id)
        return corrected

    async def test_golden_fallback_correction_and_restart(self):
        self.cli.side_effect = [result("error"), result(text="invalid"), result(text="corrected")]
        first, actor = await self.call()
        self.assertEqual((first.text, actor), ("invalid", "backup:second"))
        self.engine.store = StateStore(self.store.db_path)
        with self.assertRaisesRegex(SchemaValidationError, "already dispatched"):
            await self.call()
        corrected = self.correct()
        await self.call(corrected)
        with self.assertRaisesRegex(SchemaValidationError, "Stale"):
            await self.call()
        invoked, completed = self.events("role_invoked"), self.events()
        self.assertEqual([(p["correction"], p["attempt"]) for p in invoked], [(0, 1), (0, 2), (1, 1)])
        self.assertEqual(len({p["call_id"] for p in invoked}), 3)
        self.assertEqual(len({p["artifact_key"] for p in invoked}), 3)
        self.assertEqual(first.artifact_key, invoked[1]["artifact_key"])
        self.assertEqual(first.call_id, invoked[1]["call_id"])
        root = self.engine._runtime_dir("v1")
        for entry, done in zip(invoked, completed, strict=True):
            self.assertEqual(entry, {k: done[k] for k in entry})
            self.assertEqual(entry["purpose"], "task_review")
            self.assertEqual(entry["template_sha256"], hashlib.sha256(b"TASK V1").hexdigest())
            key = entry["artifact_key"]
            self.assertRegex(key, r"^[a-zA-Z0-9_-]{1,120}$")
            self.assertEqual((root / "prompts" / f"{key}.md").read_text(), "TASK V1\n\n---\n\ncandidate")
            self.assertTrue((root / "out" / f"{key}.json").is_file())
            self.assertNotIn("cost_usd", done)
        self.assertEqual(self.store.get_repair_state(TASK).repairs_used, 0)

    async def test_invalid_template_is_not_a_dispatch(self):
        for command, model in [([], "m"), (["cli", "{bad}"], "m"), (["cli"], "m@high"),
                               (["cli"], "m@high+fast")]:
            if self.events():
                self.next_request()
            self.cfg.providers["main"].command = command
            self.role.model = model
            self.assertEqual((await self.call())[1], "backup:second")
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["backup"] * 4)
        self.assertEqual([e["reason"] for e in self.events("review_target_skipped")], ["template_error"] * 4)

    async def test_real_cli_startup_vs_started_error_and_legacy(self):
        self.cfg.providers["backup"].command = [sys.executable, "-c", "raise SystemExit(126)", "{model}"]
        with patch("vibebaton.engine.run_provider_cli", run_provider_cli):
            from vibebaton import cli_runner
            start = cli_runner._start_cli_process

            async def launch(cmd, *args):
                if "print(42)" in cmd:
                    raise PermissionError("denied")
                return await start(cmd, *args)

            with patch.object(cli_runner, "_start_cli_process", launch):
                with self.assertRaises(_ReviewerUnavailable):
                    await self.call()
                legacy = self.store.create_run(self.repo, self.rfc_path, run_id="old")
                with self.assertRaises(PermissionError):
                    await self.engine._invoke_role(legacy, self.role.name, "old", self.repo, "old", {}, cfg=self.cfg)
        self.assertEqual([e["failure_kind"] for e in self.events()], ["startup_error", "cli_error"])
        self.assertTrue((self.engine._runtime_dir("old") / "prompts/old.md").read_text().startswith("LEGACY"))

    async def test_http_and_auth(self):
        self.cfg.providers["main"].type = "http"
        with patch("vibebaton.http_provider.run_http_provider", side_effect=[result("error"), result("auth_failed")]):
            await self.call()
            self.next_request()
            self.cli.return_value = result("auth_failed")
            with self.assertRaises(_ProviderAuthExpired):
                await self.call()
        self.assertEqual([e["failure_kind"] for e in self.events()], ["http_error", "", "auth_failed", "auth_failed"])

    async def test_billing_and_cooldown(self):
        self.cli.side_effect = [result("rate_limited", quota_kind="billing_exhausted"), result(), result()]
        await self.call()
        self.next_request()
        await self.call()
        self.assertEqual([e["provider"] for e in self.events()], ["main", "backup", "backup"])
        self.role.fallback.clear()
        self.next_request()
        with self.assertRaises(_ProviderQuotaExhausted):
            await self.call()
        self.assertEqual(self.cli.await_count, 3)

    async def test_over_limit_primary_uses_cooling_backup(self):
        for name, delay in (("main", self.cfg.policies.max_quota_sleep_sec + 1000), ("backup", 2)):
            self.store.trigger_provider_cooldown(name, [delay], "busy", explicit_wait_sec=delay)
        self.cli.return_value = result()
        await self.call()
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["backup"])

    async def separated(self, policy, lineup, replies, wait):
        """main 和 ready 是独立评审，backup 写了这段代码。返回实际调用的席位，停下时末尾为 None。"""
        pool = frozenset({"model", "second", "third"})
        models = dict(main="model", backup="second", ready="third")
        self.cfg.providers["ready"] = replace(self.cfg.providers["main"], name="ready")
        self.role.provider, self.role.model = lineup[0], models[lineup[0]]
        self.role.fallback = [FallbackTarget(name, models[name]) for name in lineup[1:]]
        before = len(self.events())

        async def reply(*args, **kwargs):
            answer = replies.pop(0)
            return answer() if callable(answer) else answer

        self.cli.side_effect = reply
        ledger = rs.WriterLedger([rs.WriterRecord("task", TASK.target_id, "second", "execute", False)])
        with (patch.object(self.store, "load_review_separation_snapshot",
                           return_value=(policy, rs.ActivationSnapshot(True, pool, pool, {}))),
              patch.object(self.store, "writer_ledger", return_value=ledger),
              patch.object(self.engine, "_wait_provider_cooldown", side_effect=wait)):
            try:
                await self.call()
                stopped = []
            except _ProviderQuotaExhausted:
                stopped = [None]
        return [e["provider"] for e in self.events()][before:] + stopped

    async def test_rate_limit_passes_a_review_only_to_an_independent_model(self):
        """default 限流时换给没写这段代码的评审，作者最后才轮到。strict 照旧等原评审，因为审过就不能修。"""
        limited, broken, done = result("rate_limited"), result("error"), result()
        too_long = result("rate_limited", retry_after_sec=self.cfg.policies.max_quota_sleep_sec + 1000)

        def outlasts():
            self.store.reset_provider_backoff("main")
            return broken

        def relapses():
            self.store.trigger_provider_cooldown("main", [300], "another task", explicit_wait_sec=300)
            return broken

        every = ["main", "backup", "ready"]
        for case, lineup, cooling, replies, default, strict in (
            ("short", every, {}, [limited, done], ["main", "ready"], ["main", "wait", "main"]),
            ("too long to wait", every, {}, [too_long, done], ["main", "ready"], ["main", None]),
            ("already cooling", every, {"main": 300}, [done], ["ready"], ["wait", "main"]),
            ("both cooling", every, {"main": 300, "ready": 600}, [done], ["wait", "main"], ["wait", "main"]),
            ("replacement fails", every, {}, [limited, broken, done],
             ["main", "ready", "wait", "main"], ["main", "wait", "main", "ready"]),
            ("replacement fails after the limit is over", every, {}, [limited, outlasts, done],
             ["main", "ready", "main"], ["main", "wait", "main", "ready"]),
            ("only the writer left", every[:2], {}, [limited, done], ["main", "wait", "main"], ["main", "wait", "main"]),
            ("only the writer left, too long", every[:2], {}, [too_long], ["main", None], ["main", None]),
            ("limited, then fails", every[:2], {}, [limited, broken, done],
             ["main", "wait", "main", "backup"], ["main", "wait", "main", None]),
            ("limited, then fails while its provider is limited again", every[:2], {}, [limited, relapses, limited, done],
             ["main", "wait", "main", "backup", "wait", "backup"], ["main", "wait", "main", None]),
            ("the writer is the first choice", ["backup", "ready"], {}, [limited, too_long, done],
             ["backup", "ready", "wait", "backup"], ["ready", "wait", "ready", None]),
        ):
            for policy, expected in (("default", default), ("strict", strict)):
                with self.subTest(case=case, policy=policy):
                    waited = []

                    async def wait(run_id, name, *args, **kwargs):
                        waited.append(len(self.events()) - before)
                        self.store.reset_provider_backoff(name)

                    for name, delay in cooling.items():
                        self.store.trigger_provider_cooldown(name, [delay], "busy", explicit_wait_sec=delay)
                    before = len(self.events())
                    seats = await self.separated(policy, lineup, list(replies), wait)
                    for index in reversed(waited):
                        seats.insert(index, "wait")
                    self.assertEqual(seats, expected)
                for name in every:
                    self.store.reset_provider_backoff(name)
                self.next_request()

    async def test_restart_does_not_pass_a_limited_review_to_the_writer(self):
        """等待途中被杀掉再恢复：限流的评审仍排在作者前面，已因别的原因失败的不再等。"""
        limited = result("rate_limited")

        def relapses():
            self.store.trigger_provider_cooldown("main", [300], "another task", explicit_wait_sec=300)
            return result("error")

        for lineup, replies, last, recovered in (
            (["main", "backup", "ready"], [limited] * 5, "ready", ["main", "ready"]),
            (["main", "backup"], [limited, relapses], "backup", ["backup"]),
        ):
            async def killed(run_id, name, *args, **kwargs):
                if name == last:
                    raise asyncio.CancelledError
                self.store.reset_provider_backoff(name)

            with self.subTest(last=last):
                self.store.trigger_provider_cooldown(last, [9000], "busy", explicit_wait_sec=9000)
                with self.assertRaises(asyncio.CancelledError):
                    await self.separated("default", lineup, list(replies), killed)
                for name in recovered:
                    self.store.reset_provider_backoff(name)
                self.assertEqual(await self.separated("default", lineup, [result()], killed), [last])
            self.next_request()

    async def test_ready_fallback_failure_preserves_short_wait_target(self):
        self.cfg.providers["ready"] = replace(self.cfg.providers["main"], name="ready")
        self.role.fallback.append(FallbackTarget("ready", "third"))
        for name, delay in (("main", self.cfg.policies.max_quota_sleep_sec + 1000), ("backup", 2)):
            self.store.trigger_provider_cooldown(name, [delay], "busy", explicit_wait_sec=delay)
        self.cli.side_effect = [result("error"), result()]
        await self.call()
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["ready", "backup"])

    async def test_primary_recovers_during_failed_fallback(self):
        ready = False

        async def reply(*args, **kwargs):
            nonlocal ready
            ready = True
            return result("error") if self.cli.await_count == 1 else result()

        self.cli.side_effect = reply
        with patch.object(self.store, "get_provider_cooldown",
                          side_effect=lambda name: int(name == "main" and not ready)):
            await self.call()
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["backup", "main"])

    async def test_auth_failure_identifies_only_attempted_seat(self):
        delay = self.cfg.policies.max_quota_sleep_sec + 100
        self.store.trigger_provider_cooldown("main", [delay], "busy", explicit_wait_sec=delay)
        self.cli.return_value = result("auth_failed")
        with self.assertRaises(_ProviderAuthExpired) as caught:
            await self.call()
        self.assertEqual([e["provider"] for e in self.events("role_invoked")], ["backup"])
        self.assertEqual(caught.exception.provider, "backup")

    async def test_rate_limit_with_no_wait(self):
        self.cli.side_effect = [result("rate_limited"), result()]
        await self.call(max_rate_limit_waits=0)
        self.assertGreater(self.store.get_provider_cooldown("main"), 0)
        self.assertEqual([e["provider"] for e in self.events()], ["main", "backup"])

    async def test_internal_and_cancel_propagate(self):
        for error in (asyncio.CancelledError(), RuntimeError(), OSError("evidence"), FileNotFoundError()):
            if self.events("role_invoked"):
                self.next_request()
            self.cli.side_effect = error
            with self.assertRaises(type(error)):
                await self.call()
        self.assertFalse(self.events("role_fallback"))
        self.assertEqual(self.store.get_repair_state(TASK), self.state)

    async def test_pause_during_fallback(self):
        async def pause(*args, **kwargs):
            self.store.update_run_status("v1", RunStatus.PAUSED)
            return result("error")
        self.cli.side_effect = pause
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(self.cli.await_count, 1)

    async def check_limit(self, key):
        self.store.log_event("v1", "limits_in_force", payload={key: 1})
        self.cli.return_value = result("error", cost_usd=1)
        with self.assertRaises(RunLimitPause):
            await self.call()
        self.assertEqual(len(self.events("role_invoked")), 1)
        self.assertEqual(self.events("limit_reached")[0]["limit"], key)
        self.assertEqual(self.store.get_repair_state(TASK), self.state)

    async def test_invocation_limit(self):
        await self.check_limit("max_invocations")

    async def test_time_limit(self):
        await self.check_limit("max_model_minutes")

    async def test_cost_limit(self):
        await self.check_limit("max_reported_cost_usd")

    async def test_missing_template_and_unknown_contract(self):
        self.engine.package_root = self.repo
        (self.templates / "repair_v1_task_review.md").unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            await self.call()
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created'", ('{"repair_contract":2}',))
        with self.assertRaises(SchemaValidationError):
            await self.call()
        self.cli.assert_not_awaited()

    async def test_scope_candidate_change_and_milestone(self):
        newer = awaiting_review(2, self.state)
        scope = replace(newer.pending.request, review_kind="scope")
        self.store.commit_repair(TASK, ReviewDispatch(scope, newer.gate_suite), expected_revision=0,
                                 operation_id="scope", request_id=self.request.review_id)
        with self.assertRaisesRegex(SchemaValidationError, "Stale"):
            await self.call()
        await self.call(scope)
        node = replace(TASK, node_kind="milestone", target_id="M1")
        state = awaiting_review(node=node)
        self.store.commit_repair(node, state, expected_revision=None, operation_id="start", request_id=None)
        (self.templates / "repair_v1_milestone_review.md").write_text("MILESTONE V1", encoding="utf-8")
        await self.call(state.pending.request)
        self.assertEqual([e["purpose"] for e in self.events()], ["task_scope_review", "milestone_review"])
        self.assertTrue(self.cli.await_args.kwargs["prompt"].startswith("MILESTONE V1"))

    async def test_missing_primary_and_ineligible_fallback(self):
        self.role.provider = "removed"
        self.role.fallback.insert(0, FallbackTarget("host_native", "unused"))
        self.assertEqual((await self.call())[1], "backup:second")
        self.assertEqual(self.cli.await_count, 1)

    async def test_workspace_and_internal_startup_faults(self):
        with patch("vibebaton.engine.run_provider_cli", run_provider_cli):
            for exc in (OSError(5, "IO error"), ValueError("internal"), PermissionError(13, "cwd", str(self.repo))):
                if self.events("role_invoked"):
                    self.next_request()
                with patch("vibebaton.cli_runner._start_cli_process", side_effect=exc):
                    with self.assertRaises(type(exc)):
                        await self.call()
        self.assertFalse(self.events("role_fallback"))
        self.assertEqual(self.store.get_repair_state(TASK), self.state)

    async def test_scene_preference_and_evidence_error(self):
        self.cli.side_effect = [result("timeout"), result()]
        await self.call(preferred=["backup:scene"])
        self.assertEqual([e["provider"] for e in self.events()], ["backup", "main"])
        self.next_request()
        self.cli.side_effect = None
        self.cli.return_value = result()
        with patch("pathlib.Path.write_text", side_effect=OSError("output")):
            with self.assertRaisesRegex(OSError, "output"):
                await self.call()
        self.assertEqual(len(self.events()), 3)
        self.assertFalse(self.events("role_fallback"))
        self.assertEqual([e["reason"] for e in self.events("scene_fallback")], ["timeout"])

    async def test_orphan_output_blocks_reservation_without_charging(self):
        self.git["resolve_ref_sha"].return_value = self.request.candidate.candidate_sha
        request_hash = hashlib.sha256(self.request.review_id.encode()).hexdigest()[:8]
        call_id = "f" * 32
        key = f"T_review_1_c0_{request_hash}_x0_a1_{call_id}"
        old = self.engine._runtime_dir("v1") / "out" / f"{key}.json"
        old.parent.mkdir(exist_ok=True)
        old.write_text("stale", encoding="utf-8")
        with patch("vibebaton.engine.uuid.uuid4") as uuid4:
            uuid4.return_value.hex = call_id
            with self.assertRaises(FileExistsError):
                await self.engine._invoke_review_call(
                    request=self.request, reviewer_role=self.role.name, prompt="candidate",
                    workdir=self.repo, artifact_key="T_review_1", overrides={}, cfg=self.cfg,
                )
        self.assertEqual(old.read_text(), "stale")
        self.assertFalse(self.events("role_invoked"))
        self.cli.assert_not_awaited()

    async def test_bounded_reset_retries(self):
        self.role.fallback.clear()
        self.cli.return_value = result("rate_limited", reliable_reset=True, reset_at=1.0)
        with patch.object(self.store, "trigger_provider_cooldown", return_value=0):
            with self.assertRaises(_ProviderQuotaExhausted):
                await self.call(max_rate_limit_waits=1)
        self.assertEqual([e["attempt"] for e in self.events()], [1, 2])

    async def test_template_skip_before_auth(self):
        self.cfg.providers["main"].command = []
        self.cli.return_value = result("auth_failed")
        with self.assertRaises(_ProviderAuthExpired) as caught:
            await self.call()
        self.assertEqual(caught.exception.provider, "backup")

    async def test_combined_parameter(self):
        self.cfg.providers["main"].command = ["cli", "--model={model_name}", "--profile={effort}:{speed}"]
        self.role.model = "model@high"
        self.assertEqual((await self.call())[1], "backup:second")
        self.assertEqual(len(self.events()), 1)

    async def test_zero_wait_no_reset(self):
        self.cfg.policies.max_quota_sleep_sec = 0
        self.role.fallback.clear()
        self.store.trigger_provider_cooldown("main", [86400], "busy")
        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=AssertionError("unexpected wait")):
            with self.assertRaises(_ProviderQuotaExhausted):
                await self.call()
        self.assertFalse(self.events("quota_cooldown_wait"))

    async def test_new_reset_retained_after_failed_backup(self):
        self.cli.side_effect = [result("rate_limited", reliable_reset=True, reset_at=1),
                                result("error"), result()]
        with patch.object(self.store, "trigger_provider_cooldown", return_value=16):
            await self.call(max_rate_limit_waits=1)
        self.assertEqual([e["provider"] for e in self.events()], ["main", "backup", "main"])

    async def test_cooling_preferred_recovers_after_main_failure(self):
        self.role.fallback.clear()
        self.cli.side_effect = [result("error"), result()]
        with patch.object(self.store, "get_provider_cooldown",
                          side_effect=lambda name: int(name == "backup" and not self.cli.await_count)):
            await self.call(preferred=["backup:scene"])
        self.assertEqual([e["model"] for e in self.events()], ["model", "scene"])

    async def test_bounded_reset_after_failed_backup(self):
        limited = result("rate_limited", reliable_reset=True, reset_at=1)
        self.cli.side_effect = [limited, result("error"), limited]
        with patch.object(self.store, "trigger_provider_cooldown", return_value=16):
            with self.assertRaises(_ProviderQuotaExhausted):
                await self.call(max_rate_limit_waits=1)
        self.assertEqual([e["provider"] for e in self.events()], ["main", "backup", "main"])

    async def test_inflight_and_empty_context_cannot_dispatch(self):
        with self.assertRaisesRegex(SchemaValidationError, "context"):
            await self.call(context_hash="")
        self.cli.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.call()
        with self.assertRaisesRegex(SchemaValidationError, "already dispatched"):
            await self.call()
        self.assertEqual(len(self.events("role_invoked")), 1)

    def test_untrusted_review_body_cannot_report_usage_or_quota(self):
        from vibebaton.cli_runner import parse_cli_output_and_usage
        doc = json.dumps({"verdict": "PASS", "target_id": "T1", "error": "insufficient balance",
                          "usage": {"prompt_tokens": 1000000}})
        parsed = parse_cli_output_and_usage(doc, "", None, provider_type="cli",
                                            command=["raw"], provider_name="raw", review=True)
        self.assertIsNone(parsed.error)
        self.assertEqual(parsed.prompt_tokens, 0)
        self.assertEqual(json.loads(parsed.text)["target_id"], "T1")

    async def test_terminal_error_variations(self):
        line = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "PASS"}})
        for item in (dict(type="status", status="FAILED", message="401 unauthorized"),
                     dict(type="item.completed", item={"type": "error", "message": "401 unauthorized"}),
                     dict(type="rate_limit_event", rate_limit_info={"status": "rejected"})):
            with self.subTest(item=item):
                response = await self.raw_reply(line + "\n" + json.dumps(item))
                self.assertNotEqual(response.status, "ok")

    async def test_tool_output_does_not_supply_quota_evidence(self):
        benign = dict(type="item.completed", item={"type": "command_execution", "text": "insufficient balance"})
        failure = dict(type="turn.failed", error={"message": "429 rate limit exceeded"})
        response = await self.raw_reply(json.dumps(benign) + "\n" + json.dumps(failure))
        self.assertEqual((response.status, response.quota_kind), ("rate_limited", "window_cooldown"))

    async def test_invalid_provider_error_is_safe_for_storage(self):
        msg = json.dumps(dict(type="turn.failed", error={"message": "429 rate limit exceeded \ud800"}))
        res = await self.raw_reply(msg)
        self.assertEqual(res.status, "rate_limited")
        res.failure_excerpt().encode("utf-8")
        res.quota_summary.encode("utf-8")

    def test_response_status_cannot_be_outvoted_by_output_text(self):
        from vibebaton.openai_responses import parse_responses_completion_for_http
        for status in ("failed", "cancelled", "in_progress", "incomplete"):
            with self.subTest(status=status), self.assertRaises(ValueError):
                parse_responses_completion_for_http(json.dumps({"status": status, "error": {
                    "code": "server_error"}, "output_text": "PASS"}).encode(), review=True)

    async def test_wrapped_write_options_and_broken_fields_never_dispatch(self):
        for options in (["--approval-mode", "yolo"], ["--permission-mode=workspace-write"],
                        ["--sandbox=danger-full-access"], ["--prompt={"], ["--prompt={}"], ["--prompt=}"]):
            self.cfg.providers["main"].command = ["node", "driver.js", "--model", "{model_name}", *options]
            with self.subTest(options=options):
                self.assertEqual((await self.call())[1], "backup:second")
            self.next_request()

    async def test_cooldown_extension_cannot_renew_review_wait(self):
        self.cfg.policies.max_quota_sleep_sec = 1
        self.role.fallback.clear()
        self.store.trigger_provider_cooldown("main", [1], "short", explicit_wait_sec=0.6)
        async def extend():
            await asyncio.sleep(0.1)
            self.store.trigger_provider_cooldown("main", [10], "extended", explicit_wait_sec=10)
        extension = asyncio.create_task(extend())
        try:
            with self.assertRaises(_ProviderQuotaExhausted):
                await asyncio.wait_for(self.call(), 3)
        finally:
            await extension
        self.cli.assert_not_awaited()

    async def test_error_envelope_without_message(self):
        for tail in (dict(type="status", status="FAILED"),
                     dict(type="item.completed", item={"type": "error", "code": "denied"}),
                     dict(type="turn.failed", error={"code": "invalid_request_error"})):
            with self.subTest(tail=tail):
                doc = json.dumps(dict(type="item.completed", item=dict(type="agent_message", text="PASS")))
                reply = await self.raw_reply(doc + "\n" + json.dumps(tail))
                self.assertEqual(reply.status, "error")

    async def test_partial_verdict_cannot_charge_or_change_quota(self):
        for field in ("summary", "change_checks", "delta_result", "nitpicks", "reviewer"):
            with self.subTest(field=field):
                raw = json.dumps({field: "x", "usage": {"prompt_tokens": 1000000}, "error": "insufficient balance"})
                reply = await self.raw_reply(raw)
                self.assertEqual((reply.status, reply.prompt_tokens, reply.cost_usd), ("ok", 0, None))
                self.assertEqual(json.loads(reply.text)[field], "x")

    async def test_oversized_wait_does_not_escape_dispatch(self):
        for digits in (380, 5000):
            reply = await self.raw_reply(json.dumps(dict(type="turn.failed", error={
                "message": "429 rate limit wait " + "9" * digits + " seconds"})))
            self.assertEqual(reply.status, "rate_limited")
            self.assertIsNone(reply.retry_after_sec)

    async def test_wrapper_config_cannot_enable_write(self):
        for tokens in (["--no-sandbox"], ["-c", 'sandbox_mode="workspace-write"'],
                       ["--config=sandbox_mode=workspace-write"], ["--config", "sandbox_mode = danger-full-access"]):
            self.cfg.providers["main"].command = ["node", "agent.js", "-m", "{model_name}", *tokens]
            with self.subTest(tokens=tokens):
                self.assertEqual((await self.call())[1], "backup:second")
            self.next_request()

    async def http_result(self, body, *, responses=True, review=True, status=200, auth_pattern=None):
        from vibebaton.cli_runner import invoke_provider
        provider = ProviderConfig("stub", type="http", base_url="https://example.invalid/v1",
                                  model_pricing={"model": {"input_per_1m": 2, "output_per_1m": 2}})
        if auth_pattern:
            provider.auth_error_regex = auth_pattern
        with patch("vibebaton.http_provider.resolve_http_api_key", return_value="fixture-key"), patch(
                "vibebaton.http_provider._post_chat_completions_with_headers",
                return_value=(status, {}, body if isinstance(body, bytes) else json.dumps(body).encode())), patch(
                "vibebaton.opencode_api.is_opencode_url", return_value=responses), patch(
                "vibebaton.opencode_api.resolve_opencode_target", return_value=("responses", provider.base_url)):
            return await invoke_provider(provider, model="model", prompt="review", effort=None, cwd=self.repo,
                                         output_file=None, review_startup=review)

    async def test_http_review_and_legacy_are_isolated(self):
        for status, content in (("completed", ""), ("incomplete", "PASS")):
            body = {"status": status, "output_text": content}
            with self.subTest(status=status):
                legacy = await self.http_result(body, review=False)
                self.assertEqual((legacy.status, legacy.text), ("ok", content))
                current = await self.http_result(body)
                self.assertEqual(current.status, "ok" if status == "completed" else "error")

    async def test_http_failure_separates_body_from_metering(self):
        for status in ("incomplete", "failed"):
            body = dict(status=status, output_text="insufficient balance",
                        usage={"input_tokens": 1000000, "output_tokens": 7})
            with self.subTest(status=status):
                reply = await self.http_result(body)
                self.assertEqual((reply.status, reply.prompt_tokens, reply.completion_tokens), ("error", 1000000, 7))
                self.assertAlmostEqual(reply.cost_usd, 2.000014)
                self.assertNotIn("insufficient balance", reply.stderr)

    async def test_http_error_outweighs_chat_text(self):
        for extra in ({"error": {"code": "server_error"}}, {}):
            reply = await self.http_result(dict(choices=[{"finish_reason": "error", "message": {
                "content": "PASS"}}], **extra), responses=False)
            self.assertEqual(reply.status, "error")

    async def test_impossible_http_usage_is_a_provider_error(self):
        reply = await self.http_result(dict(status="completed", output_text="PASS", usage={
            "input_tokens": 42, "input_tokens_details": {"cached_tokens": 99}}))
        self.assertEqual(reply.status, "error")

    async def test_bad_envelope_never_exposes_an_embedded_review(self):
        result = json.dumps(dict(type="result", result="PASS", usage={"input_tokens": 1000000}))
        for wrapper in ("\n[\n%s\n]", '```json\n{"target_id":"WRONG","blocking_issues":[\n%s\n]}\n```',
                        'prefix\n%s\ntrailing junk', '{"item":\n%s'):
            with self.subTest(wrapper=wrapper):
                doc = wrapper % result
                reply = await self.raw_reply(doc)
                self.assertEqual((reply.text, reply.prompt_tokens), (reply.stdout, 0))
                self.assertEqual(reply.text.strip().splitlines(), doc.strip().splitlines())

    async def test_terminal_error_precedes_body_even_without_message(self):
        for content in (dict(type="result", result="PASS", error={"code": "server_error"}),
                        dict(type="turn.completed", status="failed", error="401 unauthorized"),
                        dict(error={"message": "401 unauthorized"})):
            with self.subTest(content=content):
                reply = await self.raw_reply(json.dumps(content))
                self.assertEqual(reply.status, "error" if "result" in content else "auth_failed")
        for rc in (0, 1):
            reply = await self.raw_reply(json.dumps({"error": {"message": "insufficient balance"}}), rc)
            self.assertEqual(reply.quota_kind, "billing_exhausted")

    async def test_partial_assistant_message_is_not_terminal(self):
        for kind in ("item.started", "item.updated"):
            reply = await self.raw_reply(json.dumps(dict(type=kind, item=dict(type="agent_message", text="PASS"))))
            self.assertNotEqual(reply.text, "PASS")

    async def test_error_record_with_model_text_never_changes_quota(self):
        doc = dict(type="result", is_error=True, errors=["internal error"],
                   result=json.dumps(dict(verdict="PASS", summary="insufficient balance")))
        self.assertEqual((await self.raw_reply(json.dumps(doc))).status, "error")

    async def test_review_keeps_separate_dsh_metering(self):
        from vibebaton.cli_runner import parse_cli_output_and_usage
        stream = "\n".join(map(json.dumps, [
            {"type":"assistant","message":"Draft","usage":{"prompt_tokens":100,"completion_tokens":20,"cached_tokens":15}},
            {"token_usage":{"input_tokens":50,"output_tokens":10,"cached_input_tokens":5},
             "metrics":{"input_tokens":30,"output_tokens":8,"cache_read_input_tokens":10}},
            {"type":"message","message":{"role":"assistant","content":"Final answer"}},
        ]))
        reply = parse_cli_output_and_usage(stream, "", None, provider_type="cli", command=["dsh", "--json"],
                                           provider_name="local", review=True)
        self.assertEqual((reply.text, reply.prompt_tokens, reply.completion_tokens, reply.cached_tokens),
                         ("Final answer", 180, 38, 30))

    async def test_write_switches_after_expansion(self):
        for opt in ("-sworkspace-write", "-csandbox_mode=workspace-write", "--{model}"):
            self.cfg.providers["main"].command = ["node", "driver.js", "-m", "{model}", opt]
            with self.subTest(opt=opt):
                self.assertEqual((await self.call(overrides={self.role.name:"yolo"}))[1], "backup:second")
            self.next_request()

    async def test_incomplete_message_under_success(self):
        incomplete = dict(type="message", status="incomplete", content="PASS")
        self.assertEqual((await self.http_result(dict(status="completed",output=[incomplete]))).status, "error")
        choice = dict(finish_reason="stop", message={"content":"PASS"})
        for body in (dict(status="error",choices=[choice]),dict(choices=[dict(choice,error={"code":"failure"})])):
            with self.subTest(body=body):
                self.assertEqual((await self.http_result(body,responses=False)).status, "error")

    async def test_early_http_failures_retain_valid_usage(self):
        for failure in ({"error": {"code":"failure"}},
                        {"choices":[{"finish_reason":"content_filter","message":{"content":None}}]}):
            reply = await self.http_result(dict(failure, usage={"prompt_tokens":1000000,"completion_tokens":7}),
                                           responses=False)
            self.assertEqual(reply.status,"error")
            self.assertAlmostEqual(reply.cost_usd,2.000014)

    async def test_non_success_http_uses_service_message(self):
        for body in (b"insufficient balance", b'{"message":"insufficient balance"}'):
            with self.subTest(body=body):
                reply = await self.http_result(body, responses=False, status=429)
                self.assertEqual(reply.quota_kind, "billing_exhausted")

    async def test_anthropic_turn_must_be_final(self):
        msg = dict(type="message", stop_reason="pause_turn", content=[dict(type="text", text="PASS")])
        with patch("vibebaton.anthropic_messages.is_anthropic_api", return_value=True):
            self.assertEqual((await self.http_result(msg,responses=False)).status,"error")

    async def test_only_finished_assistant_turns_can_approve(self):
        def agent(status):
            return dict(type="item.completed", item=dict(type="agent_message", status=status, text="PASS"))
        for records in (
            [dict(type="turn.started"), agent("completed"), dict(type="item.updated",item={"type":"agent_message"})],
            [agent("failed")], [dict(type="result", subtype="error_during_execution", result='{"verdict":"PASS"}')],
            [dict(type="result", stop_reason="max_tokens", result='{"verdict":"PASS"}')],
            [dict(event="result", result=dict(status="SUCCESS", response="PASS", error="failed"))],
        ):
            with self.subTest(records=records):
                reply = await self.raw_reply("\n".join(map(json.dumps, records)))
                self.assertNotEqual(reply.status, "ok")
        good = [dict(type="turn.started"), agent("completed"), dict(type="turn.completed")]
        clean = await self.raw_reply("\n".join(map(json.dumps, good)))
        self.assertEqual((clean.status, clean.text), ("ok", "PASS"))

    async def test_duplicate_transport_fields(self):
        reply = await self.raw_reply('{"type":"result","is_error":true,"is_error":false,"result":"PASS"}')
        self.assertNotEqual((reply.status, reply.text), ("ok", "PASS"))
        body = b'{"status":"failed","status":"completed","output_text":"PASS"}'
        self.assertNotEqual((await self.http_result(body)).status, "ok")

    async def test_http_source_and_terminal_marker(self):
        bad = [
            (True, dict(status="completed", output=[dict(type="message", role="user", content="PASS")])),
            (False, dict(choices=[dict(message=dict(role="user",content="PASS"),finish_reason="stop")])),
            (False, dict(choices=[dict(message=dict(role="assistant",content="PASS"),finish_reason=None)])),
        ]
        for proto,doc in bad:
            with self.subTest(doc=doc):
                self.assertEqual((await self.http_result(doc,responses=proto)).status,"error")
        with patch("vibebaton.anthropic_messages.is_anthropic_api", return_value=True):
            msg = dict(type="message",role="user",stop_reason="end_turn",content=[dict(type="text",text="PASS")])
            self.assertEqual((await self.http_result(msg,responses=False)).status,"error")

    async def test_failed_claude_cannot_attribute_quota_to_answer(self):
        doc = dict(type="result", is_error=True, result=json.dumps(dict(verdict="PASS", summary="insufficient balance")))
        reply = await self.raw_reply(json.dumps(doc),0,"--output-format","json")
        self.assertEqual(reply.status, "error")

    async def test_progress_and_nested_message(self):
        from vibebaton.cli_runner import parse_cli_output_and_usage
        for command, records, expected in [
            (["dsh","--json"], [dict(type="progress",usage={"prompt_tokens":1000000}),
                                dict(message=dict(role="assistant",content="PASS"))],1000000),
            (["claude","--output-format","stream-json"],[dict(type="stream_event",event={"type":"message_start"}),
                dict(type="result",subtype="success",result="PASS",usage={"input_tokens":42})],42),
        ]:
            with self.subTest(command=command):
                reply = parse_cli_output_and_usage("\n".join(map(json.dumps,records)), "", None,
                            provider_type="cli",command=command,provider_name="local",review=True)
                self.assertEqual((reply.text, reply.prompt_tokens), ("PASS",expected))

    async def test_structured_quota_evidence(self):
        import time
        stamp = int(time.time())+600
        for err,kind in ((dict(code="insufficient_quota"),"billing_exhausted"),
                         (dict(data=dict(statusCode=402,message="Insufficient Balance")),"billing_exhausted"),
                         (dict(code="usage_limit_exceeded",retry_after_timestamp=stamp),"window_cooldown")):
            with self.subTest(err=err):
                reply=await self.raw_reply(json.dumps(dict(type="turn.failed",error=err)),1)
                self.assertEqual((reply.status,reply.quota_kind),("rate_limited",kind))
                if "retry_after_timestamp" in err:
                    self.assertTrue(reply.reliable_reset)
                    self.assertEqual(reply.reset_at,stamp)
        self.assertEqual((await self.raw_reply("401 unauthorized",1)).status,"auth_failed")

    async def test_non_utf8_http_error_detail_never_breaks_storage(self):
        result = await self.http_result(dict(message="insufficient balance\ud800"),responses=False,status=429)
        result.stderr.encode("utf-8")
        result.quota_summary.encode("utf-8")

    def review_stream(self, events, driver="codex"):
        from vibebaton.cli_runner import parse_cli_output_and_usage
        return parse_cli_output_and_usage("\r\n".join(json.dumps(e, ensure_ascii=False) for e in events),
                                          "", None, provider_type="cli",
                                          command=[driver, "--json"], provider_name=driver, review=True)

    def test_empty_final_answer_never_uses_an_earlier_turn(self):
        def agent(text):
            return dict(type="item.completed", item=dict(type="agent_message", text=text))
        for tail in ([agent("")], [{"type":"turn.completed"},{"type":"turn.started"}],
                     [{"type":"turn.completed"},{"type":"turn.started"},agent(" ")]):
            with self.subTest(tail=tail):
                reply = self.review_stream([{"type":"turn.started"},agent("PASS"),*tail,{"type":"turn.completed"}])
                self.assertFalse(reply.text.strip())
        for key in ("content", "message", "text"):
            with self.subTest(key=key):
                reply = self.review_stream([{"role":"assistant",key:"PASS"},{"role":"assistant",key:""}],"dsh")
                self.assertFalse(reply.text.strip())

    def test_jsonl_uses_only_lf_and_supports_untyped_dsh(self):
        for separator in ("\u2028", "\u2029", "\u0085"):
            doc = json.dumps({"summary":"a"+separator+"b"}, ensure_ascii=False)
            reply = self.review_stream([dict(type="item.completed",item=dict(type="agent_message",text=doc)),
                                        dict(type="turn.completed",usage={"input_tokens":42})])
            self.assertEqual((reply.text,reply.prompt_tokens),(doc,42))
            for key in ("content","message","text"):
                with self.subTest(key=key):
                    result = self.review_stream([{key:doc,"usage":{"prompt_tokens":42}}],"dsh")
                    self.assertEqual((result.text,result.prompt_tokens),(doc,42))

    async def test_truncated_capture_preserves_terminal_usage_but_not_pass(self):
        line = json.dumps(dict(type="result",result="PASS",usage={"input_tokens":42,"output_tokens":7}))
        with patch("vibebaton.cli_runner.MAX_CAPTURE_BYTES", 150):
            reply = await self.raw_reply("x"*800+"\n"+line,0,"--output-format","stream-json")
        self.assertTrue(reply.output_truncated)
        self.assertEqual((reply.prompt_tokens,reply.completion_tokens),(42,7))

    async def test_unpaired_surrogate_in_structured_quota_is_persistable(self):
        for name in ("insufficient_quota", "usage_limit_exceeded"):
            raw = json.dumps({"type":"turn.failed","error":{"code":name,"message":"bad\ud800"}})
            reply = await self.raw_reply(raw)
            self.assertEqual(reply.status, "rate_limited")
            reply.quota_summary.encode("utf-8")
            self.store.trigger_provider_cooldown(name,[1],reply.failure_excerpt(),quota_kind=reply.quota_kind,
                                                 rate_limit_summary=reply.quota_summary)

    def test_final_answer_precedes_file_and_older_messages(self):
        from vibebaton.cli_runner import parse_cli_output_and_usage
        message = dict(type="item.completed",item=dict(type="agent_message",text="PASS"))
        samples = [
            ("codex", [dict(type="turn.started"),message,dict(type="turn.completed"),
                       dict(type="turn.started"),dict(type="turn.completed")]),
            ("gemini", [dict(response="PASS"),dict(response="")]),
            ("agy", [dict(status="SUCCESS",response="PASS"),dict(status="SUCCESS",response="")]),
            ("claude", [dict(type="result",result="PASS"),dict(type="assistant",message={"content":""})]),
            ("dsh", [dict(role="assistant",content="PASS"),dict(role="user",content="new request")]),
            ("dsh", [dict(role="assistant",content="PASS"),dict(role="assistant")]),
        ]
        for driver, records in samples:
            with self.subTest(driver=driver):
                reply=parse_cli_output_and_usage("\n".join(map(json.dumps,records)),"","PASS",provider_type=driver,
                                                  command=[driver],provider_name=driver,review=True)
                self.assertNotEqual(reply.text,"PASS")

    def test_only_completed_assistant_payload_is_eligible(self):
        for bad in (
            dict(type="message",message=dict(role="assistant",status="failed",error="401 unauthorized",content="PASS")),
            dict(type="result",result=dict(role="user",content="PASS")),
            dict(role="assistant",message=dict(role="user",content="PASS")),
            dict(type="assistant",status="in_progress",content="PASS"),
            dict(type="item.completed",status="failed",item=dict(type="agent_message",text="PASS")),
            dict(type="turn.failed",item=dict(type="command_execution")),
            dict(type="turn.completed",status="in_progress"),
        ):
            driver="codex" if "item" in bad or bad.get("type","").startswith("turn.") else "dsh"
            with self.subTest(bad=bad):
                self.assertTrue(self.review_stream([bad],driver).error)

    async def test_noisy_stream_cannot_erase_failed_turn(self):
        failure = dict(type="turn.failed",summary="provider",error={"message":"401 unauthorized"},
                       usage=dict(input_tokens=42,output_tokens=7))
        for prefix in ("","warning\n","[]\n"):
            with self.subTest(prefix=prefix):
                reply=await self.raw_reply(prefix+json.dumps(failure))
                self.assertEqual((reply.status,reply.prompt_tokens,reply.completion_tokens),("auth_failed",42,7))

    async def test_contract_marker_stays_in_verdict(self):
        for extra in (dict(type="result",result="PASS"),dict(error="insufficient balance")):
            raw=json.dumps(dict(extra,repair_contract=99,usage={"input_tokens":1000000}))
            reply=await self.raw_reply(raw)
            self.assertEqual((reply.status,reply.prompt_tokens,reply.text.strip()),("ok",0,raw))

    async def test_complete_tail_recovers_usage_and_denies_truncated_text(self):
        line=json.dumps(dict(type="turn.completed",usage={"input_tokens":42,"output_tokens":7}))
        for extra in ("","bad\n"):
            limit=len((extra+line).encode()) + (2 if sys.platform=="win32" else 1) + extra.count("\n")*(sys.platform=="win32")
            with self.subTest(extra=extra),patch("vibebaton.cli_runner.MAX_CAPTURE_BYTES",limit):
                reply=await self.raw_reply("x"*800+"\n"+extra+line)
                self.assertTrue(reply.output_truncated)
                self.assertEqual((reply.prompt_tokens,reply.completion_tokens),(42,7))

    async def test_final_refusal_outranks_response_summary(self):
        refusal=dict(type="message",role="assistant",content=[{"type":"refusal","refusal":"declined"}])
        for earlier in ([],[dict(type="message",content="PASS")]):
            reply=await self.http_result(dict(status="completed",output=earlier+[refusal],output_text="PASS"))
            self.assertEqual(reply.status,"error")

    async def test_bounded_quota_parsing_and_error_classification(self):
        for msg,expected in ((dict(type="result",is_error=True,message="401 unauthorized"),"auth_failed"),
                             (dict(type="result",status="error",message="insufficient balance"),"rate_limited"),
                             (dict(type="item.completed",item=dict(type="error",code="insufficient_quota")),"rate_limited"),
                             (dict(type="turn.failed",error={"code":"usage_limit_exceeded","retry_after_timestamp":10**350}),"rate_limited")):
            with self.subTest(msg=msg):
                reply=await self.raw_reply(json.dumps(msg))
                self.assertEqual(reply.status,expected)
                self.assertFalse(reply.reliable_reset)

    def test_review_source_and_status_matrix(self):
        answer = json.dumps(dict(target_id="M2", reviewer="stub", verdict="PASS", summary="checked"))

        def check(driver, packet, valid=False):
            with self.subTest(driver=driver, packet=packet):
                parsed = self.review_stream([packet], driver)
                self.assertEqual(parsed.text == answer and not parsed.error, valid)

        for kind in ("assistant", "assistant_message", "message", "result", "text", "final", "done", None):
            for field in ("content", "text", "message", "result"):
                source = {field: answer}
                if kind:
                    source["type"] = kind
                check("dsh", source, True)
                for status in ("in_progress", "cancelled", "pending"):
                    check("dsh", dict(source, status=status))
                for role in ("tool", "user", "system"):
                    check("dsh", dict(source, role=role))
        for kind in ("tool", "tool_output", "tool_result", "tool_call", "system", "user", "progress"):
            check("dsh", dict(type=kind, role="assistant", content=answer))
        for driver in ("agy", "gemini"):
            wrapped = dict(event="result", result=dict(status="SUCCESS", response=answer))
            check(driver, wrapped, True)
            for flags in (dict(status="FAILED"), dict(status="IN_PROGRESS"), dict(error="failed"),
                          dict(is_error=True), dict(stop_reason="max_tokens"), dict(denied_actions=["write"]),
                          dict(role="user")):
                check(driver, {**wrapped, **flags})
            for role in ("user", "tool", "system"):
                check(driver, dict(event="result", result=dict(wrapped["result"], role=role)))
        for driver, source in [
            ("codex", dict(type="item.completed", item=dict(type="agent_message", text=answer))),
            ("claude", dict(type="result", subtype="success", result=answer)),
            ("gemini", dict(response=answer)), ("agy", dict(status="SUCCESS", response=answer)),
        ]:
            check(driver, source, True)
            for role in ("user", "tool", "system"):
                check(driver, dict(source, role=role))
                if driver == "codex":
                    check(driver, dict(source, item=dict(source["item"], role=role)))
            if driver in ("agy", "gemini"):
                for kind in ("tool", "tool_result", "tool_call", "user", "system"):
                    check(driver, dict(source, type=kind))

    def test_review_mixed_turns_keep_metering_separate(self):
        assistant = dict(type="assistant_message", role="assistant", content="answer")
        for kind in ("usage", "progress"):
            metering = dict(type=kind, usage=dict(input_tokens=42, output_tokens=7))
            result = self.review_stream([assistant, metering], "dsh")
            self.assertEqual((result.text, result.prompt_tokens, result.completion_tokens), ("answer", 42, 7))
        for driver in ("agy", "gemini"):
            for bad in ("tool_result", "user", "system"):
                body = dict(type=bad, status="SUCCESS", response="answer")
                reply = self.review_stream([dict(event="result", result=body)], driver)
                self.assertNotEqual(reply.text, "answer")
        for role in ("user", "tool"):
            mixed = dict(type="message", message=dict(role=role, content="old"))
            for tail in (dict(type="tool_output", role="assistant", content="new"), mixed):
                self.assertFalse(self.review_stream([assistant, tail], "dsh").text.strip())
                self.assertEqual(self.review_stream([tail, assistant], "dsh").text, "answer")

    def test_nonterminal_answers_and_new_threads_invalidate_prior_verdicts(self):
        answer = "review"
        item = dict(type="agent_message", text=answer)
        good = dict(type="item.completed", item=item)
        done = dict(type="turn.completed")
        for driver, terminal, incomplete in [
            ("codex", [good, done], [dict(good, item=dict(item, stop_reason="max_tokens")), done]),
            ("codex", [good, done], [good, done, dict(type="thread.started")]),
            ("claude", [dict(type="result", subtype="success", result=answer)],
             [dict(type="result", subtype="in_progress", result=answer)]),
            ("gemini", [dict(status="completed", result=answer)], [dict(status="in_progress", result=answer)]),
            ("gemini", [dict(response=answer)], [dict(type="progress", response=answer)]),
            ("agy", [dict(response=answer, status="SUCCESS")], [dict(type="progress", response=answer)]),
            ("dsh", [dict(type="assistant_message", content=answer, finish_reason="stop")],
             [dict(type="assistant_message", content=answer, finish_reason="length")]),
            ("dsh", [dict(type="message", message=dict(role="assistant", content=answer))],
             [dict(type="message", message=dict(role="assistant", content=answer, finish_reason="length"))]),
        ]:
            with self.subTest(driver=driver, incomplete=incomplete):
                clear = self.review_stream(terminal, driver)
                self.assertEqual((clear.text, clear.error), (answer, None))
                invalid = self.review_stream(incomplete, driver)
                self.assertFalse(invalid.text == answer and not invalid.error)

    async def test_bracketed_wait_keeps_provider_reset_and_cooldown(self):
        now = 1797650000.0

        async def reply(provider, message):
            command = [sys.executable, "-c", f"print({message!r});raise SystemExit(1)", "exec", "--json", "{model}"]
            return await run_provider_cli(ProviderConfig(provider, command=command), model="model",
                                          prompt="review", workdir=self.repo, prompt_file=self.repo / "request",
                                          output_file=self.repo / "response", review_startup=True)

        with patch("vibebaton.quota_parser.time.time", return_value=now):
            for tag, delay in (("retry after 10m", 600), ("retry after 6.514s", 6.514),
                               ("retry after 10s", 10), ("try again in 1m 12s", 72),
                               ("wait 500ms", .5), ("retry after 429s", 429), ("reset in 1h 20m 1.5s", 4801.5)):
                with self.subTest(tag=tag):
                    original = await reply("codex_sub", "error: 429 rate limit " + tag)
                    bracketed = await reply("codex_sub", f"error: 429 rate limit [{tag}] [request id: 401]")
                    for r in (original, bracketed):
                        self.assertEqual((r.status, r.quota_kind), ("rate_limited", "window_cooldown"))
                        self.assertEqual((r.retry_after_sec, r.reset_at, r.reliable_reset), (delay, now + delay, True))
                        wait = self.store.trigger_provider_cooldown(
                            "codex_sub_" + tag, [60, 300, 900], "test", r.retry_after_sec,
                            reset_at=r.reset_at, quota_kind=r.quota_kind)
                        self.assertAlmostEqual(wait, delay + 15, places=4)
            for msg in ("error [request id: 429]", "error [retry after 429s]", "[1,429,3]",
                        "error retry after 429s", "error retry after 401s", "error try again in 429 seconds",
                        "error wait 429ms", "error reset in 1h 429m", "error retry after 429.5s"):
                with self.subTest(msg=msg):
                    result = await reply("codex_sub", msg)
                    self.assertEqual((result.status, result.retry_after_sec, result.reset_at, result.reliable_reset),
                                     ("error", None, None, False))
            for msg in ("error: 429 rate limit [request id: wait 1m]", "error: 429 rate limit [retry after 1m extra]"):
                self.assertIsNone((await reply("codex_sub", msg)).retry_after_sec)

    async def test_service_labels_and_json_arrays_never_choose_recovery(self):
        for raw in ("error: connection failed [request id: 401]", "error: invalid response [trace=429]",
                    "[1,401,3]", "[1,429,3]", "warning: [1,429,3]", "[request id: insufficient_quota]"):
            with self.subTest(raw=raw):
                self.assertEqual((await self.raw_reply(raw,1)).status, "error")
        self.assertEqual((await self.raw_reply("error: 401 unauthorized [request id: 429]",1)).status,"auth_failed")
        limit = await self.raw_reply("error: 429 rate limit [retry after 10s]",1)
        self.assertEqual((limit.status,limit.quota_kind,limit.retry_after_sec),("rate_limited","window_cooldown",10))

    async def test_provider_limits_keep_boolean_and_nested_reset_semantics(self):
        import time
        deadline = int(time.time()) + 3459
        spend = {"spend_control_reached": True}
        free = {"spend_control_reached": False}
        reset = {"message":"Rate limit reached", "rate_limits":{"primary":{"resets_at":deadline}}}
        for loc in ("top", "responses", "choice", "message"):
            for http in (200,429):
                for signal in (spend, free, {"code": "spend_control_reached"}, reset):
                    with self.subTest(loc=loc, http=http, signal=signal):
                        choice = {"message":{"role":"assistant","content":"answer"}}
                        doc = {"choices":[choice]}
                        target = choice if loc=="choice" else choice["message"] if loc=="message" else doc
                        target["error"] = signal
                        out = await self.http_result(doc, status=http, responses=loc=="responses")
                        if signal is free:
                            self.assertNotEqual(out.quota_kind, "billing_exhausted")
                            self.assertNotEqual(out.status, "ok")
                        elif signal is reset:
                            self.assertEqual((out.status,out.quota_kind,out.reliable_reset,out.reset_at),
                                             ("rate_limited","window_cooldown",True,deadline))
                        else:
                            self.assertEqual((out.status,out.quota_kind), ("rate_limited","billing_exhausted"))
        for signal in (spend, reset):
            out = await self.http_result({"choices":[{"finish_reason":"stop",
                "message":{"role":"assistant","content":json.dumps(signal)}}]}, responses=False)
            self.assertEqual(out.status, "ok")

    async def test_colored_provider_log_does_not_change_usage_or_diagnostics(self):
        from vibebaton.cli_runner import parse_cli_output_and_usage
        usage = dict(input_tokens=1000000, output_tokens=7)
        for name, record in (
            ("codex",dict(type="turn.completed", usage=usage)),
            ("claude",dict(type="result", subtype="success", result="invalid", usage=usage)),
            ("dsh",dict(token_usage=usage)),
            ("agy",dict(event="result", result=dict(status="SUCCESS", response="invalid", usage=usage))),
            ("gemini",dict(response="invalid",stats=dict(models=dict(x=dict(tokens=dict(prompt=1000000,candidates=7)))))),
        ):
            for log in ("[WARN] retry", "\x1b[33m[WARN] retry\x1b[0m", "\x1b[1;38;5;9mWARN\x1b[0m"):
                with self.subTest(name=name, log=log):
                    raw = log + "\n" + json.dumps(record)
                    parsed = parse_cli_output_and_usage(raw,"",None,provider_type=name,command=[name],
                                                        provider_name=name,review=True)
                    self.assertEqual((parsed.prompt_tokens,parsed.completion_tokens),(1000000,7))
                    self.assertEqual(parsed.text,raw)
        auth = dict(type="result",is_error=True,errors=["401 unauthorized"],
                    usage=dict(input_tokens=42,output_tokens=7))
        raw = '{"type":"system","subtype":"init"}\n\x1b[33m[WARN] retry\x1b[0m\n' + json.dumps(auth)
        result = await self.raw_reply(raw, 0, "--output-format", "stream-json")
        self.assertEqual((result.status, result.prompt_tokens, result.completion_tokens), ("auth_failed", 42, 7))
        fake = "warning: \x1b[32m[\n" + json.dumps(auth) + "\n]\x1b[0m"
        result = await self.raw_reply(fake, 1, "--output-format", "stream-json")
        self.assertEqual((result.status,result.prompt_tokens),("error",0))

    async def test_plain_service_diagnostics_with_balanced_labels(self):
        for text, status, quota in (
            ("error: 401 unauthorized [request id: a1]", "auth_failed", ""),
            ("error: insufficient balance [request id: a1]", "rate_limited", "billing_exhausted"),
            ("error: 429 rate limit [retry after 10s]", "rate_limited", "window_cooldown"),
        ):
            with self.subTest(text=text):
                result = await self.raw_reply(text, 1)
                self.assertEqual((result.status,result.quota_kind),(status,quota))
        for text in ('warning: ["401 unauthorized"]', 'warning: {"message":"401 unauthorized"}',
                     'warning: ```json\n401 unauthorized\n```'):
            with self.subTest(text=text):
                self.assertEqual((await self.raw_reply(text, 1)).status, "error")

    async def test_http_structured_and_verbatim_service_signals(self):
        for status in (200, 429):
            result = await self.http_result(dict(status="failed", detail={"message":"insufficient_quota"}),
                                            responses=False, status=status)
            self.assertEqual((result.status,result.quota_kind),("rate_limited","billing_exhausted"))
        for text in ("401 unauthorized","登录过期"):
            for field in ("message", "detail", "error"):
                for value in (text, {"message": text}):
                    with self.subTest(text=text,field=field,value=value):
                        result = await self.http_result(dict(status="failed", **{field:value}),
                                                        responses=False, auth_pattern="^"+text+"$")
                        self.assertEqual(result.status, "auth_failed")
        doc = dict(status="failed", message=dict(role="assistant",content="401 unauthorized"))
        self.assertEqual((await self.http_result(doc,responses=False)).status, "error")

    def test_review_structured_parts_and_nested_events(self):
        verdict = json.dumps(dict(verdict="PASS", target_id="M2", summary="valid"))
        fixtures = {
            "codex": lambda text: dict(type="item.completed", item=dict(type="agent_message", text=text)),
            "claude": lambda text: dict(type="result", subtype="success", result=text),
            "dsh": lambda text: dict(type="message", content=text),
            "agy": lambda text: dict(event="result", result=dict(status="SUCCESS", response=text)),
            "gemini": lambda text: dict(response=text),
        }
        for name, wrap in fixtures.items():
            for text in (verdict, [verdict], [{"type":"text","text":verdict}],
                         [{"role":"assistant","text":verdict[:3]}, {"text":verdict[3:]}]):
                with self.subTest(name=name, valid=text):
                    self.assertEqual(self.review_stream([wrap(text)], name).text, verdict)
            for flags in (dict(role="user"), dict(status="in_progress"), dict(stop_reason="max_tokens"),
                          dict(is_error=True), dict(finish_reason="length"), dict(event="tool_result"),
                          dict(event="step_update"), dict(type="tool_result"), dict(event="progress")):
                with self.subTest(name=name, flags=flags):
                    partial = [{"text":verdict[:5]}, dict(flags, text=verdict[5:])]
                    for value in ([dict(flags, text=verdict)], partial, [dict(flags, text=""), verdict]):
                        reply = self.review_stream([wrap(value)], name)
                        self.assertFalse(reply.text == verdict and not reply.error, value)
        for event in ("step_update", "tool_result", "progress", "init"):
            for driver in ("agy", "gemini"):
                record = dict(event="result", result=dict(event=event, status="SUCCESS", response=verdict))
                with self.subTest(event=event, driver=driver):
                    self.assertNotEqual(self.review_stream([record], driver).text, verdict)
            for field in ("content", "text", "result", "message"):
                record = {"type": "message", field: {"event": event, "text": verdict}}
                with self.subTest(event=event, field=field):
                    self.assertNotEqual(self.review_stream([record], "dsh").text, verdict)

    async def test_log_boundaries_preserve_independent_provider_evidence(self):
        from vibebaton.cli_runner import parse_cli_output_and_usage
        usage = dict(input_tokens=1000000, output_tokens=7)
        terminal = dict(type="turn.completed", usage=usage)
        result = dict(type="result", subtype="success", result="invalid", usage=usage)
        for provider, flags, frame in (
            ("codex", ["codex", "exec", "--json"], terminal),
            ("dsh", ["dsh", "--json"], dict(token_usage=usage)),
            ("agy", ["agy"], dict(event="result", result=dict(status="SUCCESS", response="invalid", usage=usage))),
            ("gemini", ["gemini"], dict(response="invalid", stats=dict(models=dict(
                x=dict(tokens={"prompt": 1000000, "candidates": 7}))))),
            ("raw", ["cli"], result),
        ):
            good = parse_cli_output_and_usage(json.dumps(frame), "", None, provider_type="cli", command=flags,
                                              provider_name=provider, review=True)
            self.assertEqual((good.prompt_tokens, good.completion_tokens), (1000000, 7))
            for prefix in ("warning", "[2026-12-17 11:20:00] [WARN] retry", "[module 4/8] warning"):
                with self.subTest(provider=provider, prefix=prefix):
                    raw = prefix + "\n" + json.dumps(frame)
                    out = parse_cli_output_and_usage(raw, "", None, provider_type="cli", command=flags,
                                                      provider_name=provider, review=True)
                    self.assertEqual((out.prompt_tokens, out.completion_tokens), (1000000, 7))
                    self.assertEqual(out.text, raw)
        warning = "[2026-12-17 11:20:00] [WARN] retry"
        auth = dict(type="result",is_error=True,errors=["401 unauthorized"],usage=usage)
        for preamble, end, args in [(dict(type="thread.started"),terminal,("exec","--json")),
                                    (dict(type="system",subtype="init"),auth,("--output-format","stream-json"))]:
            with self.subTest(preamble=preamble):
                doc = "\n".join([json.dumps(preamble),warning,json.dumps(end)])
                out = await self.raw_reply(doc, 0, *args)
                self.assertEqual((out.prompt_tokens, out.completion_tokens), (1000000, 7))
                if end is auth:
                    self.assertEqual(out.status, "auth_failed")

    async def test_log_prefix_never_exposes_nested_usage_or_errors(self):
        usage = dict(input_tokens=1000000, output_tokens=7)
        frames = [dict(type="turn.completed", usage=usage),
                  dict(type="result", subtype="success", result="PASS", usage=usage),
                  dict(type="result", is_error=True, errors=["401 unauthorized"], usage=usage)]
        for prefix in ("warning: ", "\ufeff", "[2026-12-17] warning: "):
            for envelope in ('{"target_id":"WRONG","blocking_issues":[\n%s\n]}', '[\n%s\n]',
                             '```json\n%s\n```', '~~~json\n%s\n~~~'):
                for frame in frames:
                    with self.subTest(prefix=prefix, frame=frame, envelope=envelope):
                        raw = prefix + envelope % json.dumps(frame)
                        out = await self.raw_reply(raw, 0, "--output-format", "stream-json")
                        self.assertEqual((out.status, out.prompt_tokens, out.completion_tokens), ("ok", 0, 0))
                        self.assertEqual(out.text, out.stdout)

    async def test_http_specific_error_survives_other_service_layers(self):
        for outer, kind in (("401 unauthorized", "auth_failed"), ("insufficient_quota", "rate_limited")):
            for field in ("error", "message", "detail"):
                for location in ("choice", "message"):
                    for flip in (False, True):
                        with self.subTest(outer=outer, field=field, location=location, flip=flip):
                            generic = "Generation failed"
                            message = {"content": "PASS", "role": "assistant"}
                            item = {"message": message, "finish_reason": "error"}
                            target = item if location == "choice" else message
                            target["error"] = {"message": outer if flip else generic}
                            doc = {"status": "failed", field: generic if flip else outer, "choices": [item]}
                            res = await self.http_result(doc, responses=False)
                            self.assertEqual(res.status, kind)
                            if kind == "rate_limited":
                                self.assertEqual(res.quota_kind, "billing_exhausted")
        bad = {"message":{"content":"401 unauthorized insufficient_quota","role":"assistant","error":"invalid"}}
        self.assertEqual((await self.http_result({"status":"failed", "choices":[bad]},responses=False)).status,"error")

    def test_every_dsh_payload_field_checks_the_inner_source(self):
        for field in ("content", "text", "result", "message"):
            good = dict(role="assistant", type="message", text="answer")
            for flags in (dict(role="user"), dict(type="tool_result"), dict(status="in_progress"),
                          dict(stop_reason="max_tokens"), dict(finish_reason="length"), dict(is_error=True)):
                with self.subTest(field=field, flags=flags):
                    packet = dict(type="message", **{field: {**good, **flags}})
                    parsed = self.review_stream([packet], "dsh")
                    self.assertFalse(parsed.text == "answer" and not parsed.error)
            self.assertEqual(self.review_stream([{field: good}], "dsh").text, "answer")

    def test_nested_progress_never_supplies_the_verdict(self):
        for driver in ("agy", "gemini"):
            for kind in ("progress", "step_update", "tool_result"):
                packet = dict(event="result", result=dict(type=kind, status="SUCCESS", response="answer"))
                with self.subTest(driver=driver, kind=kind):
                    parsed = self.review_stream([packet], driver)
                    self.assertFalse(parsed.text == "answer" and not parsed.error)
            packet = dict(event="result", result=dict(type="response", status="SUCCESS", response="answer"))
            self.assertEqual(self.review_stream([packet], driver).text, "answer")

    async def test_warning_preserves_only_standalone_provider_records(self):
        usage = dict(input_tokens=1000000, output_tokens=7)
        complete = dict(type="turn.completed", usage=usage)
        result = dict(type="result", subtype="success", result="invalid", usage=usage)
        auth = dict(type="result", is_error=True, errors=["401 unauthorized"], usage=usage)
        for prefix in ("warning", "[WARN] retry"):
            for frame in (complete, result, auth):
                with self.subTest(prefix=prefix, frame=frame):
                    flags = () if frame is complete else ("--output-format", "stream-json")
                    reply = await self.raw_reply(prefix + "\n" + json.dumps(frame), 0, *flags)
                    self.assertEqual((reply.prompt_tokens, reply.completion_tokens), (1000000, 7))
                    if frame is auth:
                        self.assertEqual(reply.status, "auth_failed")
                    else:
                        self.assertEqual(reply.text, reply.stdout)

    async def test_warning_cannot_expose_nested_transport_records(self):
        for frame in (dict(type="turn.completed", usage=dict(input_tokens=1000000, output_tokens=7)),
                      dict(type="result", is_error=True, errors=["401 unauthorized"]),
                      dict(type="turn.failed", error={"message": "401 unauthorized"})):
            flags = ("--output-format", "stream-json") if frame["type"] == "result" else ()
            for wrap in ('{"target_id":"WRONG","blocking_issues":[\n%s\n]}', '[\n%s\n]',
                         '```json\n%s\n```', '~~~json\n%s\n~~~', '{"item":\n%s'):
                with self.subTest(wrap=wrap, kind=frame["type"]):
                    source = "warning\n" + wrap % json.dumps(frame)
                    reply = await self.raw_reply(source, 0, *flags)
                    self.assertEqual((reply.status, reply.prompt_tokens, reply.completion_tokens), ("ok", 0, 0))
                    self.assertEqual(reply.text, reply.stdout)
                    if frame["type"] == "result":
                        failed = await self.raw_reply(source, 1, *flags)
                        self.assertEqual(failed.status, "error")

    async def test_claude_intermediate_tools_and_summary_are_not_new_answers(self):
        import copy
        from tests.test_live_output import CLAUDE_EVENTS_FROM_SPEC
        stream = copy.deepcopy(CLAUDE_EVENTS_FROM_SPEC)
        stream[1]["message"]["stop_reason"] = "tool_use"
        last, summary = stream[-1], stream[2]
        for frames in (stream, [last, summary], [*stream, summary]):
            with self.subTest(count=len(frames)):
                res = await self.raw_reply("\n".join(map(json.dumps, frames)), 0, "--output-format", "stream-json")
                self.assertEqual((res.status, res.text), ("ok", last["result"]))
        partial = [last, dict(type="stream_event", event={"type": "message_start"})]
        res = await self.raw_reply("\n".join(map(json.dumps, partial)), 0, "--output-format", "stream-json")
        self.assertNotEqual(res.text, last["result"])

    async def test_failed_http_status_keeps_specific_choice_error(self):
        for location in ("choice", "message"):
            for detail, status in (("401 unauthorized", "auth_failed"), ("insufficient_quota", "rate_limited")):
                with self.subTest(location=location, detail=detail):
                    choice = {"finish_reason": "error", "message": {"role": "assistant", "content": "PASS"}}
                    target = choice if location == "choice" else choice["message"]
                    target["error"] = {"message": detail}
                    res = await self.http_result(dict(status="failed", choices=[choice]), responses=False)
                    self.assertEqual(res.status, status)
                    if status == "rate_limited":
                        self.assertEqual(res.quota_kind, "billing_exhausted")

    def test_dsh_source_status_and_stop_reason_are_checked_together(self):
        cases = [
            dict(type="tool_result", role="assistant", content="PASS"),
            dict(type="message", result={"role":"user","content":"PASS"}),
            dict(role="assistant",status="in_progress",content="PASS"),
            dict(type="message", message={"role":"assistant","content":"PASS","stop_reason":"max_tokens"}),
            dict(type="message",role="assistant",result={"role":"tool","content":"PASS"}),
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                r=self.review_stream([bad],"dsh")
                self.assertFalse(r.text=="PASS" and not r.error)

    def test_turn_boundaries_invalidate_earlier_answers(self):
        agy=dict(event="result", result=dict(status="SUCCESS",response="PASS"))
        done=dict(type="turn.completed",usage={"input_tokens":42,"output_tokens":7})
        for driver,events in [
            ("agy",[agy,dict(event="result",result=dict(status="SUCCESS",usage={}))]),
            ("agy",[agy,dict(event="init"),dict(event="step_update",status="ACTIVE")]),
            ("agy",[dict(event="result",result=dict(status="IN_PROGRESS",response="PASS"))]),
            ("codex",[dict(type="item.completed",item=dict(type="agent_message",text="PASS")),done,done]),
            ("claude",[dict(type="result",result="PASS"),dict(type="stream_event",event={"type":"message_start"})]),
        ]:
            with self.subTest(driver=driver,events=events):
                r=self.review_stream(events,driver)
                self.assertFalse(r.text=="PASS" and not r.error)
                if driver=="codex":
                    self.assertEqual((r.prompt_tokens,r.completion_tokens),(84,14))

    async def test_noisy_stream_preserves_separate_billing_and_failed_result(self):
        docs=[dict(type="turn.completed",usage=dict(input_tokens=42,output_tokens=7)),
              dict(type="result",is_error=True,subtype="error_during_execution",
                   errors=["401 unauthorized"],usage=dict(input_tokens=42,output_tokens=7))]
        for i,d in enumerate(docs):
            with self.subTest(i=i):
                r=await self.raw_reply("warning\n"+json.dumps(d),0,*(() if not i else ("--output-format","json")))
                self.assertEqual((r.prompt_tokens,r.completion_tokens),(42,7))
                if i:
                    self.assertEqual(r.status,"auth_failed")

    async def test_nested_http_diagnostics_reach_recovery(self):
        for location in ("choice","message"):
            for message,status in (("401 unauthorized","auth_failed"),("insufficient_quota","rate_limited")):
                with self.subTest(location=location,message=message):
                    choice={"finish_reason":"error","message":{"role":"assistant","content":"PASS"}}
                    target=choice if location=="choice" else choice["message"]
                    target["error"]={"message":message}
                    r=await self.http_result({"choices":[choice]},responses=False)
                    self.assertEqual(r.status,status)

    async def test_write_only_templates_are_not_review_seats(self):
        for binary, flag in (("qwen", "--yolo"), ("aider", "--yes"),
                             ("copilot", "--allow-all-tools"), ("custom", "--yolo")):
            with self.subTest(binary=binary):
                self.cfg.providers["main"].command = [binary, "--model", "{model_name}", flag]
                self.assertEqual((await self.call())[1], "backup:second")
            self.next_request()

    async def raw_reply(self, doc, rc=0, *flags):
        cmd = [sys.executable, "-c", f"print({doc!r});raise SystemExit({rc})", "{model}", *flags]
        provider = ProviderConfig("raw", command=cmd, auth_error_regex="401 unauthorized")
        return await run_provider_cli(provider, model="model", prompt="review", workdir=self.repo,
                                      prompt_file=self.repo / "request", output_file=self.repo / "response",
                                      review_startup=True)

    async def test_structured_failure_retains_usage(self):
        failure = dict(type="turn.failed", error={"message": "401 unauthorized"},
                       usage={"input_tokens": 42, "output_tokens": 7})
        reply = await self.raw_reply(json.dumps(failure))
        self.assertEqual((reply.status, reply.prompt_tokens, reply.completion_tokens), ("auth_failed", 42, 7))

    async def test_error_envelope_cannot_approve(self):
        line = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "PASS"}})
        for rc in (0, 1):
            with self.subTest(rc=rc):
                reply = await self.raw_reply(line + "\n" + json.dumps({
                    "type": "turn.failed", "error": {"message": "401 unauthorized"}}), rc)
                self.assertEqual(reply.status, "auth_failed")

    async def test_mixed_protocol_review_objects_stay_raw(self):
        for extra in (dict(role="assistant", content="nested"), dict(type="result", result="nested")):
            doc = json.dumps(dict(candidate_id="WRONG", verdict="PASS", **extra))
            with self.subTest(doc=doc):
                reply = await self.raw_reply(doc)
                self.assertEqual(json.loads(reply.text)["candidate_id"], "WRONG")

    async def test_malformed_error_fields_do_not_escape(self):
        for body in ({"event": []}, {"type": {}}, {"type": [], "event": {}}):
            with self.subTest(body=body):
                reply = await self.raw_reply(json.dumps(body), 1)
                self.assertEqual(reply.status, "error")

    async def test_structured_zero_exit_quota(self):
        for msg, billing in (("429 rate limit exceeded", False), ("insufficient balance", True)):
            with self.subTest(msg=msg):
                reply = await self.raw_reply(json.dumps({"type": "result", "is_error": True,
                                                         "result": msg}), 0, "--output-format", "json")
                self.assertEqual(reply.status, "rate_limited")
                self.assertEqual(reply.quota_kind == "billing_exhausted", billing)

    async def test_fixed_cli_cannot_retain_write_access(self):
        main = self.cfg.providers["main"]
        main.type = "fixed"
        main.command = ["codex", "exec", "--sandbox", "workspace-write", "-m", "{model}", "-"]
        await self.call()
        actual = self.cli.call_args.args[0].command
        self.assertIn("read-only", actual)
        self.assertNotIn("workspace-write", actual)
        self.assertIn("workspace-write", main.command)

    async def test_nested_placeholder_skips_without_metering(self):
        self.cfg.providers["main"].command = ["cli", "--model={{model}}"]
        self.store.log_event("v1", "limits_in_force", payload={"max_invocations": 1})
        self.assertEqual((await self.call())[1], "backup:second")
        self.assertEqual([c["provider"] for c in self.events("role_invoked")], ["backup"])

    async def test_structured_auth_error_on_successful_process(self):
        from vibebaton.cli_runner import run_provider_cli
        p = self.cfg.providers["main"]
        p.command = [sys.executable, "-c", """print('{"type":"result","is_error":true,"result":"401 unauthorized"}')""",
                     "--output-format", "json", "{model}"]
        p.auth_error_regex = "401 unauthorized"
        self.role.fallback.clear()
        with patch("vibebaton.engine.run_provider_cli", run_provider_cli):
            with self.assertRaises(_ProviderAuthExpired):
                await self.call()
        self.assertEqual(self.events()[-1]["status"], "auth_failed")

    async def test_billing_exhausted_during_cooldown_blocks_dispatch(self):
        self.role.fallback.clear()
        self.store.trigger_provider_cooldown("main", [10], "short")
        async def exhaust(*a, **kw):
            self.store.trigger_provider_cooldown("main", [10], "balance", quota_kind="billing_exhausted")
            return False
        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=exhaust):
            with self.assertRaises(_ProviderQuotaExhausted):
                await self.call()
        self.cli.assert_not_awaited()
        self.assertFalse(self.events("role_invoked"))
        self.assertTrue(self.engine._provider_is_billing_exhausted("main"))

    async def test_removed_override_skips_default(self):
        _, actor = await self.call(overrides={self.role.name: "removed:model@high"})
        self.assertEqual(actor, "backup:second")
        self.assertEqual(self.events("review_target_skipped")[0]["reason"], "provider_missing")

    async def test_both_shipped_dsh_targets(self):
        for patch_name, model in (("opencode-go", "deepseek-v4.1-flash@max"), ("deepseek", "deepseek-flash@high")):
            self.cfg.providers["main"].command = [
                "dsh", "--patch", "{package_root}/presets/dsh-headless-" + patch_name + ".patch.yml",
                "--permission-mode", "workspace-write", "-"]
            _, actor = await self.call(overrides={self.role.name: model})
            self.assertEqual(actor, "main:" + model)
            self.assertIn("read-only", self.cli.call_args.args[0].command)
            self.next_request()

    async def test_dsh_unsupported_effort_and_speed_skip_before_dispatch(self):
        for patch_name, model in (("opencode-go", "deepseek-v4.1-flash@xhigh"),
                                  ("deepseek", "deepseek-flash@medium"),
                                  ("deepseek", "deepseek-flash@high+fast")):
            self.cfg.providers["main"].command = [
                "dsh", "--patch", "{package_root}/presets/dsh-headless-" + patch_name + ".patch.yml", "-"]
            _, actor = await self.call(overrides={self.role.name: model})
            self.assertEqual(actor, "backup:second")
            self.next_request()
        self.assertEqual([e["provider"] for e in self.events()], ["backup"] * 3)

    async def test_json_command_literal(self):
        self.cfg.providers["main"].command = ["cli", "{model}", '--format={"a": {"b": 2}}']
        self.assertEqual((await self.call())[1], "main:model")

    async def test_limit_precedes_cooldown(self):
        self.store.log_event("v1", "limits_in_force", payload={"max_invocations": 1})
        self.role.fallback.clear()
        self.cli.return_value = result("rate_limited", retry_after_sec=5)
        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=AssertionError("unexpected wait")):
            with self.assertRaises(RunLimitPause):
                await self.call()
        self.assertEqual(self.cli.await_count, 1)
        self.assertFalse(self.events("quota_cooldown_wait"))

    async def test_malformed_targets_do_not_consume_last_call(self):
        for token in ("--prompt={prompt_file", "--prompt={prompt file}", None):
            self.store.log_event("v1", "limits_in_force", payload={"max_invocations": len(self.events()) + 1})
            if token:
                self.cfg.providers["main"].command = [sys.executable, "{model}", token]
            else:
                self.cfg.providers["main"].type = "http"
            _, actor = await self.call(overrides={self.role.name: "model" if token else "@high"})
            self.assertEqual(actor, "backup:second")
            self.next_request()

    async def test_short_cooldown_while_queued_prefers_ready_backup(self):
        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=AssertionError("unexpected wait")):
            await self.check_queued_cooldown(10)

    async def test_cooldown_changed_while_queued(self):
        await self.check_queued_cooldown(self.cfg.policies.max_quota_sleep_sec + 100)

    async def check_queued_cooldown(self, delay):
        main = self.cfg.providers["main"]
        main.max_concurrency = 1
        async with self.engine._provider_slot(main):
            pending = asyncio.create_task(self.call())
            await asyncio.sleep(0)
            self.store.trigger_provider_cooldown("main", [delay], "busy", explicit_wait_sec=delay)
        self.assertEqual((await pending)[1], "backup:second")

    async def test_stale_queue_does_not_repeat_failed_seat(self):
        main, backup = self.cfg.providers["main"], self.cfg.providers["backup"]
        main.max_concurrency = backup.max_concurrency = 1
        self.store.log_event("v1", "limits_in_force", payload={"max_invocations": 2})
        self.cli.side_effect = [result("error"), result()]
        async with self.engine._provider_slot(backup):
            async with self.engine._provider_slot(main):
                calls = [asyncio.create_task(self.call()) for _ in range(2)]
                await asyncio.sleep(0)
            for _ in range(10):
                await asyncio.sleep(0)
        outcomes = await asyncio.gather(*calls, return_exceptions=True)
        self.assertEqual([e["provider"] for e in self.events()], ["main", "backup"])
        self.assertTrue(any(isinstance(o, SchemaValidationError) for o in outcomes))

    async def test_unrelated_approval_cannot_resume_login(self):
        self.role.fallback.clear()
        self.cli.return_value = result("auth_failed")
        with self.assertRaises(_ProviderAuthExpired):
            await self.call()
        for kind in ("general", "task_scope_amendment"):
            self.store.open_decision("v1", kind, "M1", TASK.target_id, self.request.candidate.candidate_sha)
            self.store.resolve_decision("v1", "approve")
            with self.assertRaises(_ProviderAuthExpired):
                await self.call()
            self.assertEqual(self.cli.await_count, 1)

    async def test_wrong_login_binding_never_authorizes_retry(self):
        self.role.fallback.clear()
        self.cli.return_value = result("auth_failed")
        with self.assertRaises(_ProviderAuthExpired) as caught:
            await self.call()
        details = dict(caught.exception.review_details, provider="main")
        for mismatch in (dict(review_id="old"), dict(call_id="old"), dict(model="other"), dict(provider="backup")):
            self.store.open_decision("v1", "general", "M1", TASK.target_id, self.request.candidate.candidate_sha,
                                     reason="auth_expired", details=details | mismatch)
            self.store.resolve_decision("v1", "approve")
            with self.assertRaises(_ProviderAuthExpired):
                await self.call()
        self.assertEqual(self.cli.await_count, 1)

    async def test_login_recovery_preserves_auth_seat(self):
        self.cfg.providers["main"].command = []
        self.cli.side_effect = [result("auth_failed"), result()]
        with self.assertRaises(_ProviderAuthExpired) as caught:
            await self.call()
        await self.engine._request_auth_decision("v1", caught.exception, milestone_id="M1", task_id=TASK.target_id,
                                                 candidate_sha=self.request.candidate.candidate_sha)
        self.store.resolve_decision("v1", "approve")
        self.assertEqual((await self.call())[1], "backup:second")

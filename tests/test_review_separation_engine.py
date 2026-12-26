"""使用离线 CLI、真实候选和 SQLite 验证职责分离。"""
import json
import unittest
from unittest.mock import Mock, patch

from tests import test_node_models_engine as nodes, test_repair_engine as repair, test_repair_recovery as recovery
from tests.test_repair_routing import BACKUP, EXPERT
from vibebaton import review_separation as rs
from vibebaton.cli_runner import CLIResult
from vibebaton.config import FallbackTarget, parse_config_dict
from vibebaton.engine import _ReviewerUnavailable
from vibebaton.schemas import RunStatus


def freeze(store, rid, policy="strict", active=True):
    models = frozenset({"author", "independent"})
    store.save_review_separation_snapshot(rid, policy, rs.ActivationSnapshot(active, models, models, {}))


class ConfiguredDispatchTests(unittest.TestCase):
    def test_resolve_routes_all_card_actions_to_the_bound_decision(self):
        from vibebaton.web_server import _CanvasRequestHandler

        for action in ("reassign_reviewer", "redo", "abort", "waive_once"):
            with self.subTest(action=action):
                handler = Mock()
                store = handler.server.store
                store.get_run.return_value = dict(status="WAITING_HUMAN", start_sha=None)
                store.resolve_decision.return_value = dict(run_status="PAUSED", should_start_daemon=False)
                handler._read_json_body.return_value = dict(decision=action, decision_id="D1")
                with patch("vibebaton.web_server._await_executor_exit"):
                    _CanvasRequestHandler._post_run_resolve(handler, "run")
                call = store.resolve_decision.call_args
                self.assertEqual(call.args[:2], ("run", action))
                self.assertEqual(call.kwargs["decision_id"], "D1")
                self.assertTrue(call.kwargs["require_idle_executor"])
                self.assertEqual(handler._send_json.call_args.args[0], 200)

    def test_custom_model_identity_ignores_case_and_effort(self):
        self.assertEqual(rs.identity_key("custom_http", "Unlisted-Max@high", models=()), "unlisted-max")

    def test_strict_blocks_same_writer_across_channels_case_and_effort(self):
        cfg = parse_config_dict({"policies": {"review_separation": "strict"}})
        keys = frozenset({"gpt-6.2-sol", "gemini-4-carbon"})
        snapshot = rs.ActivationSnapshot(True, keys, keys, {})
        ledger = rs.replay([(rs.WRITER_EVENT, dict(scope="task", target_id="T1",
                            model_key="gpt-6.2-sol", source="fallback", integrated=False))])
        guard = rs.dispatch_guard(cfg.policies.review_separation, snapshot, ledger, "T1", "M1", None)
        self.assertFalse(guard("CODEX_SUB", "GPT-6.2-SOL@HIGH"))
        self.assertTrue(guard("agy_sub", "gemini-4-carbon"))


class DispatchTests(nodes.NodeModelEngineCase):
    async def dispatch(self, policy, *, active=True, limited=False):
        freeze(self.store, self.run_id, policy, active)
        for key in ("author", "second"):
            self.engine._record_candidate_writer(self.run_id, "milestone", "M1", key, "execute", True)
        role = self.engine.cfg.roles["milestone_reviewer"]
        role.fallback[:] = [FallbackTarget("manual", "second"), FallbackTarget("selected", "independent")]
        if limited:
            self.replies[role.name, "M1"] = [CLIResult("rate_limited", 429, "", "429", 0, [])]
            role.fallback.pop()
        with patch.object(self.engine, "_wait_provider_cooldown",
                          side_effect=lambda *a, **kw: self.store.reset_provider_backoff("local")) as wait:
            result, actor = await self.engine._invoke_role(
                self.run_id, role.name, "review", self.repo, "check", {role.name: "local:author"},
                milestone_id="M1", candidate_predicate=self.engine._separation_guard(self.run_id, None, "M1"))
        self.assertEqual(result.status, "ok")
        if limited:
            wait.assert_awaited()
            self.assertEqual([c.target for c in self.calls], ["local:author"] * 2)
        return actor

    async def test_strict_excludes_all_writers(self):
        self.assertEqual(await self.dispatch("strict"), "selected:independent")

    async def test_default_only_excludes_last_integration(self):
        self.assertEqual(await self.dispatch("default"), "local:author")

    async def test_relaxed(self):
        self.assertEqual(await self.dispatch("relaxed"), "local:author")

    async def test_inactive(self):
        self.assertEqual(await self.dispatch("strict", active=False), "local:author")

    async def test_429_waits_without_using_writer_fallback(self):
        self.assertEqual(await self.dispatch("default", limited=True), "local:author")

    async def test_cooldown_wake_reads_intervening_writer(self):
        freeze(self.store, self.run_id)
        role = "milestone_reviewer"
        self.replies[role, "M1"] = [CLIResult("rate_limited", 429, "", "429", 0, [])]

        async def wake(*args, **kwargs):
            self.store.reset_provider_backoff("local")
            self.engine._record_candidate_writer(self.run_id, "milestone", "M1", "author", "repair", True)

        with patch.object(self.engine, "_wait_provider_cooldown", side_effect=wake):
            with self.assertRaises(_ReviewerUnavailable) as caught:
                await self.engine._invoke_role(
                    self.run_id, role, "review", self.repo, "wake", {role: "local:author"}, milestone_id="M1",
                    candidate_predicate=self.engine._separation_guard(self.run_id, None, "M1"))
        self.assertEqual(caught.exception.category, rs.ERROR_UNSATISFIABLE)
        self.assertEqual(len(self.calls), 1)

    async def test_plan_blocks_before_first_worker(self):
        freeze(self.store, self.run_id)
        task = self.plan.milestones[0].tasks[0]
        task.reviewer_role = "micro_orchestrator"
        self.use_plan()
        self.set_models("task", task.id, execute_model="local:author", review_model="manual:author")
        await self.execute(RunStatus.WAITING_HUMAN)
        self.assertFalse(self.calls)
        self.assertTrue(self.of_kind(rs.ERROR_UNSATISFIABLE))

    async def test_signoff_rechecks_node_choices(self):
        freeze(self.store, self.run_id)
        self.store.log_event(self.run_id, "guided_launch_selection", payload={"pause_after_plan": True})
        task = self.plan.milestones[0].tasks[0]
        task.reviewer_role = "micro_orchestrator"
        self.use_plan()
        await self.execute(RunStatus.WAITING_HUMAN)
        self.assertEqual(self.store.list_open_decisions(self.run_id)[0]["decision_kind"], "plan_signoff")
        self.set_models("task", task.id, execute_model="local:author", review_model="manual:author")
        self.store.resolve_decision(self.run_id, "approve")
        await self.execute(RunStatus.WAITING_HUMAN)
        self.assertFalse(self.calls)
        self.assertTrue(self.of_kind(rs.ERROR_UNSATISFIABLE))
        self.store.resolve_decision(self.run_id, "abort")
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.FAILED)
        self.assertFalse(self.store.list_open_decisions(self.run_id))

    async def test_reviewer_cannot_take_over_same_task_or_repair_milestone(self):
        freeze(self.store, self.run_id)
        for tid, mid, source in (("M1-T1", "M1", "expert"), (None, "M1", "repair")):
            self.store.log_event(self.run_id, rs.REVIEWER_EVENT, task_id=tid, milestone_id=mid, payload=dict(
                scope="task" if tid else "milestone", target_id=tid or mid, model_key="author", candidate_sha="abc"))
            guard = self.engine._separation_guard(self.run_id, tid, mid, source)
            self.assertFalse(guard("manual", "author"))
            self.assertTrue(guard("manual", "independent"))
        self.assertTrue(self.engine._separation_guard(self.run_id, "M1-T2", "M1", "repair")("local", "author"))

    async def test_round_zero_is_an_integrated_writer(self):
        freeze(self.store, self.run_id)
        self.use_plan()
        self.store.complete_task(
            self.run_id, "M1", "M1-T1", actor="local:reviewer", message="挂账",
            duration_sec=0, self_heals=0, rejects=0, escalated=False, summary="",
            scope_deferral=dict(deferral_id="D1", task_id="M1-T1", criterion_ref="1",
                                missing_behavior="保留 RFC", suggested_paths=["RFC.md"], verification_hint="检查 RFC"))
        self.set_models("milestone", "M1", fix_model="selected:fixer")
        self.replies["milestone_reviewer", "M1"] = [nodes.verdict("PASS", resolved_deferral_ids=["D1"])]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        self.assertIn(rs.WriterRecord("milestone", "M1", "fixer", "round0_repair", True),
                      self.store.writer_ledger(self.run_id).records)

    async def test_an_empty_merge_brings_in_no_writer(self):
        freeze(self.store, self.run_id)
        for kind, scope, node, key, base in (
                ("task_passed", "task", "M1-T1", "author", dict(merge_base_sha="before")),
                ("milestone_fix_applied", "milestone", "M1", "second", dict(intent=dict(target_before="before")))):
            last = self.store.writer_ledger(self.run_id).last_integrated_writer("M1")
            self.engine._record_candidate_writer(self.run_id, scope, node, key, "execute", False)
            for sha, writer in (("before", last), ("after", key)):
                self.store.log_event(self.run_id, kind, task_id=node if scope == "task" else None, milestone_id="M1",
                                     payload=dict(base, commit_sha=sha))
                self.assertEqual(self.store.writer_ledger(self.run_id).last_integrated_writer("M1"), writer)

    async def test_execution_and_repair_are_integrated(self):
        freeze(self.store, self.run_id)
        self.configure_engine(max_review_rejects=1)
        self.use_plan()
        self.set_models("milestone", "M1", fix_model="selected:fixer")
        self.replies["milestone_reviewer", "M1"] = [nodes.verdict("MINOR_FIX")]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        ledger = self.store.writer_ledger(self.run_id)
        self.assertTrue(any(r.source == "execute" and r.integrated for r in ledger.records))
        self.assertEqual(ledger.last_integrated_writer("M1"), "fixer")


class ParallelReviewTests(recovery.RecoveryFixture):
    def test_abort_defers_only_the_other_reviews_without_answering_them(self):
        run = self.create("run")
        freeze(self.store, run)
        pending = {}
        for tid in recovery.TASKS:
            state = self.start(recovery.NodeKey(run, "task", tid))
            self.store.open_decision(run, "general", "M1", tid, state.candidate.candidate_sha,
                                     reason="review_only" if tid == "C" else rs.ERROR_UNSATISFIABLE)
            pending[tid] = self.store.get_repair_state(state.node)
        first, second, third = [s.pending.decision_id for s in pending.values()]
        options = dict(decision_id=first, idempotency_key="stop")
        result = self.store.resolve_decision(run, "abort", **options)
        self.assertEqual(result, dict(run_status="FAILED", remaining_open_decisions=0, should_start_daemon=False))
        event, = self.events(run, "review_separation_resolved")
        self.assertEqual(json.loads(event["payload_json"])["deferred_review_decision_ids"], [second, third])
        answered, = self.events(run, "human_decision")
        self.assertEqual(json.loads(answered["payload_json"])["decision_id"], first)
        self.assertFalse(self.events(run, "review_separation_waived"))
        self.store.retry_failed_run(run, resume_message="go")
        for state in pending.values():
            self.assertEqual(self.store.unanswered_request(state.node), state.pending)
            self.assertIsNone(self.store.read_approval(state.approval))
        before = self.events(run)
        self.assertEqual(self.store.resolve_decision(run, "abort", **options), result)
        self.assertEqual(self.events(run), before)
        self.assertEqual(self.store.get_run(run)["status"], RunStatus.RUNNING)


class CandidateTests(unittest.IsolatedAsyncioTestCase):
    async def blocked_candidate(self):
        fixture = repair.TaskLoopTests()
        fixture.enterContext = self.enterContext
        fixture.prepare(reviewer=None, command=False)
        store = fixture.case.store
        freeze(store, "run")
        store.escalate_task("run", "T1")
        store.log_event("run", "node_model_updated", task_id="T1", payload=dict(
            node_kind="task", target_id="T1", review_model=EXPERT.provider + ":" + EXPERT.spec))
        state = await fixture.execute([fixture.right], False)
        self.assertEqual(state.repairs_used, 0)
        self.assertEqual(store.get_run("run")["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(fixture.calls, ["task_execute"])
        card = fixture.case.events(rs.ERROR_UNSATISFIABLE)[-1]
        self.assertEqual(card["candidate_sha"], state.candidate.candidate_sha)
        self.assertEqual(card["options"], ["reassign_reviewer", "waive_once", "redo", "abort"])
        with self.assertRaises(ValueError):
            store.resolve_decision("run", "approve")
        return fixture, store, state

    async def test_blocked_review_retains_candidate_and_budget(self):
        fixture, store, state = await self.blocked_candidate()
        waiting = store.list_open_decisions("run")
        for model in (None, EXPERT.provider + ":" + EXPERT.spec):  # none, and the one that wrote the task
            with self.assertRaises(ValueError):
                store.resolve_decision("run", "reassign_reviewer", review_model=model)
        self.assertEqual(store.list_open_decisions("run"), waiting)
        store.resolve_decision("run", "reassign_reviewer", review_model=BACKUP.provider + ":" + BACKUP.spec)
        resumed = store.get_repair_state(fixture.node)
        self.assertEqual(resumed.candidate, state.candidate)
        self.assertEqual(resumed.pending.kind, "review")
        await fixture.execute(["PASS"], True)
        self.assertEqual(fixture.calls, ["task_execute", "task_review"])

    async def test_redo_reopens_only_this_node(self):
        fixture, store, state = await self.blocked_candidate()
        store.resolve_decision("run", "redo")
        view = store.read_recovery(fixture.node)
        self.assertTrue(view.cycle_pending)
        self.assertIsNone(view.state.pending)
        self.assertEqual(view.state.candidate, state.candidate)
        self.assertEqual(fixture.case.events("failure_retried")[-1]["task_ids"], ["T1"])
        store.log_event("run", "node_model_updated", task_id="T1", payload=dict(
            node_kind="task", target_id="T1", review_model=BACKUP.provider + ":" + BACKUP.spec))
        await fixture.execute([fixture.right, "PASS"], True)
        self.assertEqual(fixture.calls, ["task_execute", "task_execute", "task_review"])

    async def test_abort_reopens_the_question_only_on_retry(self):
        fixture, store, _ = await self.blocked_candidate()
        decision, = store.list_open_decisions("run")
        sibling = store.open_decision("run", "general", None, None, None, reason="auth_expired")
        with self.assertRaisesRegex(ValueError, "其他待办"):
            store.resolve_decision("run", "abort", decision_id=decision["decision_id"])
        self.assertEqual(len(store.list_open_decisions("run")), 2)
        self.assertFalse(store.resolve_decision("run", "approve", decision_id=sibling)["should_start_daemon"])
        store.resolve_decision("run", "abort")
        self.assertIsNotNone(store.get_run("run")["finished_at"])
        self.assertEqual(store.get_run("run")["status"], RunStatus.FAILED)
        self.assertFalse(store.list_open_decisions("run"))
        store.retry_failed_run("run", resume_message="go")
        fx = recovery.UnifiedTaskRecoveryTests()
        fx.loop, fx.case, fx.store, fx.node = fixture, fixture.case, store, fixture.node
        await fx.scheduled([], False)
        waiting, = store.list_open_decisions("run")
        self.assertEqual(fixture.case.events(rs.ERROR_UNSATISFIABLE)[-1]["options"], rs.OPTIONS)
        store.resolve_decision("run", "waive_once", decision_id=waiting["decision_id"], source="human")
        await fx.scheduled(["PASS"])
        self.assertEqual(fixture.calls, ["task_execute", "task_review"])
